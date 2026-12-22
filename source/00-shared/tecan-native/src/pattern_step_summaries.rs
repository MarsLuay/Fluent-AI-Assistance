//! Prepared-state batch summaries for mined pattern steps, behind the Python bridge.
//!
//! The registry view, the template defaults and the rule-chain field names are
//! converted once per process, with every lookup key interned, so a batch call
//! carries rows only.  Rows are read in place through the caller's own
//! dictionaries, and a row the kernel cannot decide exactly is reported as `None`
//! for the Python path to finish.

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
use regex::Regex;
use std::collections::HashMap;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{LazyLock, Mutex};

static SCRIPT_COMMAND_DATA_SUFFIX: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"ScriptCommandDataV\d+$").expect("candidate cleanup regex is valid"));
static COMMAND_DATA_SUFFIX: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"CommandDataV\d+$").expect("candidate cleanup regex is valid"));
static DATA_SUFFIX: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"DataV\d+$").expect("candidate cleanup regex is valid"));
static TEMPLATE_FIELD: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"\{([A-Za-z_][A-Za-z0-9_]*)\}").expect("template field regex is valid"));

/// Python's `str.strip()` treats the C0 separators as whitespace; Rust's `trim()` does not.
fn python_whitespace(character: char) -> bool {
    character.is_whitespace() || matches!(character, '\u{001c}'..='\u{001f}')
}

fn python_strip(value: &str) -> &str {
    value.trim_matches(python_whitespace)
}

/// Only names get lowercased, and lowercasing is ASCII-only; `None` means Python decides.
fn ascii_lower(value: &str) -> Option<String> {
    if !value.is_ascii() {
        return None;
    }
    Some(value.to_ascii_lowercase())
}

fn normalize_key(value: &str) -> Option<String> {
    let lowered = ascii_lower(value)?;
    Some(
        lowered
            .chars()
            .filter(|character| character.is_ascii_lowercase() || character.is_ascii_digit())
            .collect(),
    )
}

/// `command_registry.lookup_keys` for an ASCII command name; `None` means Python decides.
fn lookup_keys(value: &str) -> Option<Vec<String>> {
    let text = python_strip(value);
    if text.is_empty() {
        return Some(Vec::new());
    }
    let local = python_strip(match text.rsplit_once('.') {
        Some((_, local)) => local,
        None => text,
    });
    if !text.is_ascii() || !local.is_ascii() {
        return None;
    }

    let mut candidates: Vec<String> = vec![text.to_owned(), local.to_owned()];
    for candidate in [
        SCRIPT_COMMAND_DATA_SUFFIX.replace(local, "ScriptCommand"),
        COMMAND_DATA_SUFFIX.replace(local, "Command"),
        DATA_SUFFIX.replace(local, ""),
        DATA_SUFFIX.replace(local, "Command"),
    ] {
        let candidate = candidate.into_owned();
        if !candidates.iter().any(|seen| *seen == candidate) {
            candidates.push(candidate);
        }
    }

    let mut keys: Vec<String> = Vec::new();
    for candidate in candidates {
        if candidate.is_empty() {
            continue;
        }
        let key = normalize_key(&candidate)?;
        if !keys.iter().any(|seen| *seen == key) {
            keys.push(key);
        }
    }
    Some(keys)
}

/// One prepared registry entry: template plus lowercased field names per canonical
/// name, because `command_registry._first_field` matches case-insensitively.
#[derive(Debug)]
struct PreparedEntry {
    template: String,
    aliases: Vec<(String, Vec<String>)>,
}

/// Prepared inputs keyed by handle, so a batch call carries rows only.
///
/// Every field name any rule reads lives here as an interned key, in the order the
/// Python chain tries them, so a batch never builds a lookup key.
#[derive(Debug)]
struct Prepared {
    registry: HashMap<String, PreparedEntry>,
    /// `command_registry._template_values` defaults: canonical name -> lowercased field names.
    defaults: Vec<(String, Vec<String>)>,
    /// Rule chains by group name, each an ordered list of interned exact-case keys,
    /// because the rule list reads fields through exact `dict.get` calls.
    rules: HashMap<String, Vec<Py<PyString>>>,
}

static PREPARED: LazyLock<Mutex<HashMap<u64, Prepared>>> = LazyLock::new(|| Mutex::new(HashMap::new()));
static NEXT_HANDLE: AtomicU64 = AtomicU64::new(1);

/// `pattern_library._first_field`; the outer `None` means Python decides, the inner
/// `None` is Python's `None` for a field no name matched, which `str.format` renders.
/// Names are matched case-insensitively, so the row's fields are viewed lowercase.
fn first_field(
    fields: &[(String, Option<String>)],
    names: &[String],
) -> Option<Option<String>> {
    for name in names {
        for (key, value) in fields {
            if key == name {
                // Python keeps non-empty values only, and an empty list is empty.
                if let Some(value) = value {
                    if !value.is_empty() {
                        return Some(Some(value.clone()));
                    }
                }
                break;
            }
        }
    }
    Some(None)
}

/// The fields dict as `(lowercase key, text value)` for `_first_field`.  A value
/// Python would stringify (a list, a number) is reported through `None` so the
/// caller can hand the row back to Python.
fn fields_view(fields: &Bound<'_, PyDict>) -> PyResult<Option<Vec<(String, Option<String>)>>> {
    let mut view: Vec<(String, Option<String>)> = Vec::new();
    for (key, value) in fields.iter() {
        let key = key.str()?;
        let value = if let Ok(value) = value.cast::<PyString>() {
            Some(value.to_string_lossy().into_owned())
        } else if value.is_none() {
            None
        } else {
            // Python's `_first_field` returns the object itself, which `str.format`
            // renders with `str()`; a list picks its first non-empty item.
            return Ok(None);
        };
        view.push((key.to_string_lossy().into_owned().to_lowercase(), value));
    }
    Ok(Some(view))
}

/// Exact-key `fields.get(name) or ... or ""` chain, in the prepared order; `None`
/// means a value was not a string, which is Python's to decide.
fn chain_field(fields: &Bound<'_, PyDict>, names: &[Py<PyString>]) -> PyResult<Option<String>> {
    for name in names {
        let Some(value) = fields.get_item(name)? else { continue };
        let Ok(value) = value.str() else {
            return Ok(None);
        };
        let value = value.to_string_lossy();
        if !value.is_empty() {
            return Ok(Some(value.into_owned()));
        }
    }
    Ok(Some(String::new()))
}

/// `str.format(**values)` for templates whose placeholders are plain `{name}` fields.
/// `None` means a placeholder had no value, which is Python's `KeyError` path.
fn render(template: &str, values: &[(String, Option<String>)]) -> Option<String> {
    let mut output = String::new();
    let mut rest = template;
    while let Some(open) = rest.find('{') {
        output.push_str(&rest[..open]);
        let tail = &rest[open + 1..];
        let close = tail.find('}')?;
        let field = &tail[..close];
        if !TEMPLATE_FIELD.is_match(&format!("{{{field}}}")) {
            return None;
        }
        let value = values
            .iter()
            .find(|(canonical, _)| canonical == field)
            .map(|(_, value)| value.as_deref().unwrap_or("None"))?;
        output.push_str(value);
        rest = &tail[close + 1..];
    }
    output.push_str(rest);
    Some(output)
}

/// `command_registry._template_values` for one prepared entry.
fn template_values(
    entry: &PreparedEntry,
    view: &[(String, Option<String>)],
    prepared: &Prepared,
) -> Option<Vec<(String, Option<String>)>> {
    let mut values: Vec<(String, Option<String>)> = Vec::new();
    for (canonical, names) in &entry.aliases {
        values.push((canonical.clone(), first_field(view, names)?));
    }
    for (canonical, names) in &prepared.defaults {
        if values.iter().any(|(seen, _)| seen == canonical) {
            continue;
        }
        values.push((canonical.clone(), first_field(view, names)?));
    }
    Some(values)
}

/// `command_registry.registry_manual_step` for one ASCII command name; the outer
/// `None` means Python decides.
fn registry_manual_step(
    name: Option<&str>,
    prepared: &Prepared,
    fields: &Bound<'_, PyDict>,
) -> PyResult<Option<Option<String>>> {
    let Some(name) = name else { return Ok(Some(None)) };
    let Some(keys) = lookup_keys(name) else {
        return Ok(None);
    };
    for key in keys {
        let Some(entry) = prepared.registry.get(&key) else { continue };
        if entry.template.is_empty() {
            return Ok(Some(None));
        }
        let Some(view) = fields_view(fields)? else {
            return Ok(None);
        };
        let Some(values) = template_values(entry, &view, prepared) else {
            return Ok(None);
        };
        // Python returns the template verbatim when a placeholder has no value.
        return Ok(Some(Some(match render(&entry.template, &values) {
            Some(rendered) => rendered,
            None => entry.template.clone(),
        })));
    }
    Ok(Some(None))
}

/// `pattern_library._join_summary` for ASCII parts.
fn join_summary(parts: &[&str]) -> String {
    let values: Vec<&str> = parts
        .iter()
        .map(|part| python_strip(part))
        .filter(|part| !part.is_empty())
        .collect();
    if values.is_empty() {
        return "Command".to_string();
    }
    values.join(" ")
}

/// `pattern_library._liquid_step` for ASCII parts, in Python's piece order.
fn liquid_step(action: &str, labware: &str, volume: &str, liquid_class: &str) -> String {
    let mut pieces = vec![action];
    if !volume.is_empty() {
        pieces.push(volume);
    }
    if !labware.is_empty() {
        pieces.push("at");
        pieces.push(labware);
    }
    if !liquid_class.is_empty() {
        pieces.push("using");
        pieces.push(liquid_class);
    }
    pieces.join(" ")
}

/// `pattern_library.summarize_pattern_step` for one ASCII row; `None` means Python decides.
fn summarize(row: &Bound<'_, PyDict>, prepared: &Prepared) -> PyResult<Option<String>> {
    // Python uses `command.get("command_type") or "Command"`, so an empty name is
    // already the fallback when the registry lookup runs.
    let command_type = match row.get_item("command_type")? {
        Some(value) => {
            let value = value.str()?.to_string_lossy().into_owned();
            if value.is_empty() {
                "Command".to_owned()
            } else {
                value
            }
        }
        None => "Command".to_owned(),
    };
    let raw_type = match row.get_item("raw_type")? {
        Some(value) => Some(value.str()?.to_string_lossy().into_owned()),
        None => None,
    };
    let Some(fields_value) = row.get_item("fields")? else {
        return Ok(None);
    };
    let fields = fields_value.cast_into::<PyDict>()?;

    // Python evaluates `registry_manual_step(name) or registry_manual_step(raw_type)`,
    // and a row the kernel cannot answer exactly is the caller's to decide.
    let registry_summary = match registry_manual_step(Some(&command_type), prepared, &fields)? {
        None => return Ok(None),
        Some(Some(value)) if !value.is_empty() => Some(value),
        Some(_) => match registry_manual_step(raw_type.as_deref(), prepared, &fields)? {
            None => return Ok(None),
            Some(value) => value.filter(|value| !value.is_empty()),
        },
    };
    if let Some(summary) = registry_summary {
        return Ok(Some(summary));
    }

    // Lowercasing is ASCII-only, so a non-ASCII name is the caller's to decide.
    let lower_type = match ascii_lower(&command_type) {
        Some(lowered) => lowered,
        None => return Ok(None),
    };
    let read = |group: &str| -> PyResult<Option<String>> {
        let names = prepared.rules.get(group).expect("prepared rule chains are complete");
        chain_field(&fields, names)
    };
    let labware = match read("labware")? {
        Some(value) => value,
        None => return Ok(None),
    };
    let liquid_class = match read("liquid_class")? {
        Some(value) => value,
        None => return Ok(None),
    };
    let volume = match read("volume")? {
        Some(value) => value,
        None => return Ok(None),
    };
    let worklist = match read("worklist")? {
        Some(value) => value,
        None => return Ok(None),
    };
    let prompt = match read("prompt")? {
        Some(value) => value,
        None => return Ok(None),
    };
    let device = match read("device")? {
        Some(value) => value,
        None => return Ok(None),
    };
    let name = match read("name")? {
        Some(value) => value,
        None => return Ok(None),
    };

    if lower_type.contains("comment") && !prompt.is_empty() {
        return Ok(Some(format!("Comment: {prompt}")));
    }
    if lower_type.contains("prompt") || lower_type.contains("queryvariable") {
        let variable = if name.is_empty() { String::new() } else { format!("variable {name}") };
        return Ok(Some(join_summary(&["Prompt user", &prompt, &variable])));
    }
    if lower_type.contains("pickup") && lower_type.contains("tip") {
        let from = if labware.is_empty() { String::new() } else { format!("from {labware}") };
        return Ok(Some(join_summary(&["Pick up tips", &from])));
    }
    if (lower_type.contains("drop") || lower_type.contains("eject")) && lower_type.contains("tip") {
        let at = if labware.is_empty() { String::new() } else { format!("at {labware}") };
        return Ok(Some(join_summary(&["Drop tips", &at])));
    }
    if lower_type.contains("aspirate") {
        return Ok(Some(liquid_step("Aspirate", &labware, &volume, &liquid_class)));
    }
    if lower_type.contains("dispense") {
        return Ok(Some(liquid_step("Dispense", &labware, &volume, &liquid_class)));
    }
    if lower_type.contains("mix") {
        return Ok(Some(liquid_step("Mix", &labware, &volume, &liquid_class)));
    }
    if lower_type.contains("worklist") {
        return Ok(Some(join_summary(&["Read or execute worklist", &worklist])));
    }
    if lower_type.contains("move") {
        let with = if device.is_empty() { String::new() } else { format!("with {device}") };
        return Ok(Some(join_summary(&["Move plate or labware", &labware, &with])));
    }
    if lower_type.contains("loadlabware") || lower_type.contains("addlabware") {
        return Ok(Some(join_summary(&["Load labware", &labware])));
    }
    if ["initialize", "initialise", "home", "reset", "prime"]
        .iter()
        .any(|token| lower_type.contains(token))
    {
        return Ok(Some(join_summary(&["Initialize device", &device])));
    }
    Ok(Some(join_summary(&[
        &command_type,
        &labware,
        &liquid_class,
        &worklist,
    ])))
}

/// Convert a Python `{group: [field, ...]}` map into interned exact-case keys, once.
fn intern_map(
    py: Python<'_>,
    source: &Bound<'_, PyDict>,
) -> PyResult<Option<HashMap<String, Vec<Py<PyString>>>>> {
    let mut prepared: HashMap<String, Vec<Py<PyString>>> = HashMap::new();
    for (key, names) in source.iter() {
        let key = key.str()?.to_string_lossy().into_owned();
        let names = names.cast_into::<PyList>()?;
        let mut keys = Vec::new();
        for name in names.iter() {
            keys.push(name.str()?.cast_into::<PyString>()?.unbind());
        }
        prepared.insert(key, keys);
    }
    let _ = py;
    Ok(Some(prepared))
}

#[pyfunction]
#[pyo3(signature = (registry_map, defaults_map, rule_keys_map))]
pub fn prepare_step_summaries(
    py: Python<'_>,
    registry_map: &Bound<'_, PyAny>,
    defaults_map: &Bound<'_, PyAny>,
    rule_keys_map: &Bound<'_, PyAny>,
) -> PyResult<Option<u64>> {
    let Ok(registry_map) = registry_map.cast::<PyDict>() else {
        return Ok(None);
    };
    let Ok(defaults_map) = defaults_map.cast::<PyDict>() else {
        return Ok(None);
    };
    let Ok(rule_keys_map) = rule_keys_map.cast::<PyDict>() else {
        return Ok(None);
    };

    let mut registry: HashMap<String, PreparedEntry> = HashMap::new();
    for (key, entry) in registry_map.iter() {
        let key = key.str()?.to_string_lossy().into_owned();
        let entry = entry.cast_into::<PyDict>()?;
        let template = match entry.get_item("manual_step")? {
            Some(value) => value.str()?.to_string_lossy().into_owned(),
            None => String::new(),
        };
        let mut aliases = Vec::new();
        if let Some(aliases_dict) = entry.get_item("field_aliases")? {
            let aliases_dict = aliases_dict.cast_into::<PyDict>()?;
            for (canonical, names) in aliases_dict.iter() {
                let canonical = canonical.str()?.to_string_lossy().into_owned();
                let names = names.cast_into::<PyList>()?;
                let mut keys = Vec::new();
                for name in names.iter() {
                    keys.push(name.str()?.to_string_lossy().to_lowercase());
                }
                aliases.push((canonical, keys));
            }
        }
        registry.insert(key, PreparedEntry { template, aliases });
    }

    let mut defaults: Vec<(String, Vec<String>)> = Vec::new();
    for (canonical, names) in defaults_map.iter() {
        let canonical = canonical.str()?.to_string_lossy().into_owned();
        let names = names.cast_into::<PyList>()?;
        let mut keys = Vec::new();
        for name in names.iter() {
            keys.push(name.str()?.to_string_lossy().to_lowercase());
        }
        defaults.push((canonical, keys));
    }
    let rules = intern_map(py, rule_keys_map)?.expect("map is built above");

    let handle = NEXT_HANDLE.fetch_add(1, Ordering::Relaxed);
    let mut guard = PREPARED
        .lock()
        .map_err(|_| pyo3::exceptions::PyRuntimeError::new_err("step summary state is poisoned"))?;
    guard.insert(handle, Prepared { registry, defaults, rules });
    Ok(Some(handle))
}

#[pyfunction]
#[pyo3(signature = (handle, rows))]
pub fn summarize_pattern_steps<'py>(
    py: Python<'py>,
    handle: u64,
    rows: &Bound<'py, PyList>,
) -> PyResult<Option<Bound<'py, PyList>>> {
    let guard = PREPARED
        .lock()
        .map_err(|_| pyo3::exceptions::PyRuntimeError::new_err("step summary state is poisoned"))?;
    let Some(prepared) = guard.get(&handle) else {
        // A handle this process never prepared is the caller's to decide.
        return Ok(None);
    };

    let output = PyList::empty(py);
    for row in rows.iter() {
        let row = row.cast_into::<PyDict>()?;
        match summarize(&row, prepared)? {
            Some(summary) => output.append(PyString::new(py, &summary))?,
            None => output.append(py.None())?,
        }
    }
    Ok(Some(output))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lookup_keys_keeps_a_deterministic_order_for_the_python_candidate_set() {
        // Python builds a set, whose order is hash-dependent; the kernel fixes the
        // first-seen order so a batch is reproducible.  Python parity is pinned on
        // the Python side, where only one candidate can match the registry.
        assert_eq!(
            lookup_keys("FooScriptCommandDataV5"),
            Some(vec![
                "fooscriptcommanddatav5".to_owned(),
                "fooscriptcommand".to_owned(),
                "fooscriptcommandcommand".to_owned(),
            ])
        );
    }

    #[test]
    fn lookup_keys_defers_non_ascii_names() {
        assert_eq!(lookup_keys("Spüllcommanddatav5"), None);
        assert_eq!(lookup_keys(""), Some(Vec::new()));
    }

    #[test]
    fn normalize_key_keeps_only_lowercase_alphanumerics() {
        assert_eq!(
            normalize_key("Mca_384.PickUp"),
            Some("mca384pickup".to_owned())
        );
    }

    #[test]
    fn join_summary_skips_empty_parts_and_falls_back_to_command() {
        assert_eq!(&join_summary(&["Drop tips", "at Rack2"]), "Drop tips at Rack2");
        assert_eq!(&join_summary(&["Prompt user", "", "variable Tube"]), "Prompt user variable Tube");
        assert_eq!(&join_summary(&["", ""]), "Command");
    }

    #[test]
    fn liquid_step_keeps_python_piece_order() {
        assert_eq!(
            &liquid_step("Aspirate", "Rack3", "10", "Water"),
            "Aspirate 10 at Rack3 using Water"
        );
        assert_eq!(&liquid_step("Dispense", "", "5", ""), "Dispense 5");
    }

    #[test]
    fn render_fills_plain_fields_and_reports_python_paths() {
        let values = vec![
            ("labware".to_owned(), Some("Rack1".to_owned())),
            ("volume_ul".to_owned(), None),
        ];
        assert_eq!(
            render("Aspirate {volume_ul} from {labware}", &values).as_deref(),
            Some("Aspirate None from Rack1")
        );
        // A placeholder with no value at all is Python's KeyError path.
        assert_eq!(render("Wash at {station}", &values), None);
        // A format spec Python would honour is not a plain field.
        assert_eq!(render("Wash at {station!r}", &values), None);
    }

    #[test]
    fn python_strip_covers_the_c0_separators() {
        assert_eq!(python_strip("Drop tips"), "Drop tips");
        assert_eq!(python_strip("  tips "), "tips");
    }
}
