//! Native classification of indexed commands into reusable pattern types.

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
use regex::Regex;
use std::collections::HashMap;
use std::sync::LazyLock;

static SCRIPT_COMMAND_DATA_SUFFIX: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"ScriptCommandDataV\d+$").expect("candidate cleanup regex is valid"));
static COMMAND_DATA_SUFFIX: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"CommandDataV\d+$").expect("candidate cleanup regex is valid"));
static DATA_SUFFIX: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"DataV\d+$").expect("candidate cleanup regex is valid"));

/// One command in the order Python joins it: command_type, raw_type, family, name, field JSON.
type CommandParts = [String; 5];

/// Python's `str.strip()` treats the C0 separators as whitespace; Rust's `trim()` does not.
fn python_whitespace(character: char) -> bool {
    character.is_whitespace() || matches!(character, '\u{001c}'..='\u{001f}')
}

fn python_strip(value: &str) -> &str {
    value.trim_matches(python_whitespace)
}

fn ascii_lower(value: &str) -> Option<String> {
    if !value.is_ascii() {
        return None;
    }
    Some(value.to_ascii_lowercase())
}

fn ascii_lower_alnum_compact(value: &str) -> Option<String> {
    if !value.is_ascii() {
        return None;
    }
    Some(
        value
            .chars()
            .filter(|character| character.is_ascii_lowercase() || character.is_ascii_digit())
            .collect(),
    )
}

fn normalize_key(value: &str) -> Option<String> {
    let lowered = ascii_lower(value)?;
    ascii_lower_alnum_compact(&lowered)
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
        if !candidates.iter().any(|seen| seen == &candidate) {
            candidates.push(candidate);
        }
    }

    let mut keys: Vec<String> = Vec::new();
    for candidate in candidates {
        if candidate.is_empty() {
            continue;
        }
        let key = normalize_key(&candidate)?;
        if !keys.iter().any(|seen| seen == &key) {
            keys.push(key);
        }
    }
    Some(keys)
}

fn json_string(value: &str) -> String {
    let mut out = String::from('"');
    for character in value.chars() {
        match character {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\u{08}' => out.push_str("\\b"),
            '\u{0c}' => out.push_str("\\f"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

/// `json.dumps(fields, sort_keys=True)` for a flat ASCII string map with Python separators.
fn json_fields(fields: &[(String, String)]) -> String {
    let mut sorted = fields.to_vec();
    sorted.sort_by(|a, b| a.0.cmp(&b.0));
    let body: Vec<String> = sorted
        .iter()
        .map(|(key, value)| format!("{}: {}", json_string(key), json_string(value)))
        .collect();
    format!("{{{}}}", body.join(", "))
}

fn rule_hits(haystack: &str) -> Vec<String> {
    let has = |token: &str| haystack.contains(token);
    let any = |tokens: &[&str]| tokens.iter().any(|token| haystack.contains(token));
    let mut matches = Vec::new();
    if (has("pickup") || has("pick_up") || has("pick up")) && has("tip") {
        matches.push("pick_up_tips".to_owned());
    }
    if (has("drop") || has("eject") || has("discard")) && has("tip") {
        matches.push("drop_tips".to_owned());
    }
    if has("aspirate") {
        matches.push("aspirate".to_owned());
    }
    if has("dispense") {
        matches.push("dispense".to_owned());
    }
    if has("mix") {
        matches.push("mix".to_owned());
    }
    if any(&["wash", "flush", "clean", "decontam"]) {
        matches.push("wash".to_owned());
    }
    if any(&["prompt", "queryvariable", "confirmation", "confirm"]) {
        matches.push("prompt_user".to_owned());
    }
    if has("loop") && (has("well") || has("control flow") || has("numberofloops")) {
        matches.push("loop_over_wells".to_owned());
    }
    if has("worklist") {
        matches.push("read_worklist".to_owned());
    }
    if (has("move") && any(&["plate", "labware", "rack"])) || has("gripper") {
        matches.push("move_plate".to_owned());
    }
    if has("addlabware") || has("loadlabware") || (has("load") && has("labware")) {
        matches.push("load_labware".to_owned());
    }
    if any(&["initialize", "initialise", "home", "reset", "prime"]) {
        matches.push("initialize_device".to_owned());
    }
    matches
}

/// `classify_command_pattern` for one ASCII-gated command; `None` means Python keeps authority.
fn classify_one(
    parts: &CommandParts,
    registry_map: &HashMap<String, String>,
    pattern_types: &[String],
) -> Option<Vec<String>> {
    let [command_type, raw_type, _family, name, fields_json] = parts;

    let mut registry_match: Option<String> = None;
    for candidate in [command_type.as_str(), raw_type.as_str(), name.as_str()] {
        let keys = lookup_keys(candidate)?;
        let mut hit: Option<&String> = None;
        let mut conflicting = false;
        for key in keys {
            let Some(entry) = registry_map.get(&key) else {
                continue;
            };
            if entry.is_empty() {
                continue;
            }
            match hit {
                Some(first) if first == entry => {}
                Some(_) => conflicting = true,
                None => hit = Some(entry),
            }
        }
        if conflicting {
            // Python iterates a set here, so several distinct hits make the winner unstable.
            return None;
        }
        if hit.is_some() {
            registry_match = hit.cloned();
            break;
        }
    }
    if let Some(matched) = registry_match {
        if pattern_types.iter().any(|allowed| allowed == &matched) {
            return Some(vec![matched]);
        }
    }

    let joined = format!(
        "{command_type} {raw_type} {_family} {name} {fields_json}"
    );
    let haystack = ascii_lower(&joined)?;
    Some(rule_hits(&haystack))
}

fn text_part(py: Python<'_>, value: &Bound<'_, PyAny>) -> Option<String> {
    if value.is_none() {
        return Some("None".to_owned());
    }
    if !value.get_type().is(py.get_type::<PyString>()) {
        return None;
    }
    let text = value.str().ok()?.to_string_lossy().into_owned();
    if text.is_ascii() {
        Some(text)
    } else {
        None
    }
}

/// The five joined parts of one command; `None` when the command is outside the supported subset.
fn command_parts(
    py: Python<'_>,
    command: &Bound<'_, pyo3::types::PyDict>,
) -> PyResult<Option<CommandParts>> {
    let mut parts: CommandParts = Default::default();
    for (index, field) in ["command_type", "raw_type", "family", "name"]
        .iter()
        .enumerate()
    {
        parts[index] = match command.get_item(*field)? {
            Some(value) => match text_part(py, &value) {
                Some(part) => part,
                None => return Ok(None),
            },
            None => String::new(),
        };
    }
    parts[4] = match command.get_item("fields")? {
        Some(value) => match fields_json(py, &value) {
            Some(encoded) => encoded,
            None => return Ok(None),
        },
        None => String::from("{}"),
    };
    Ok(Some(parts))
}

fn fields_json(py: Python<'_>, value: &Bound<'_, PyAny>) -> Option<String> {
    let fields = value.cast::<PyDict>().ok()?;
    let mut pairs: Vec<(String, String)> = Vec::new();
    for (key, item) in fields.iter() {
        if !key.get_type().is(py.get_type::<PyString>())
            || !item.get_type().is(py.get_type::<PyString>())
        {
            return None;
        }
        let key = key.str().ok()?.to_string_lossy().into_owned();
        let item = item.str().ok()?.to_string_lossy().into_owned();
        if !key.is_ascii() || !item.is_ascii() {
            return None;
        }
        pairs.push((key, item));
    }
    Some(json_fields(&pairs))
}

#[pyfunction]
#[pyo3(signature = (commands, registry_map, pattern_types))]
pub fn classify_command_patterns<'py>(
    py: Python<'py>,
    commands: &Bound<'py, PyAny>,
    registry_map: &Bound<'py, PyAny>,
    pattern_types: &Bound<'py, PyAny>,
) -> PyResult<Option<Bound<'py, PyList>>> {
    if !commands.get_type().is(py.get_type::<PyList>())
        || !registry_map.get_type().is(py.get_type::<PyDict>())
        || !pattern_types.get_type().is(py.get_type::<PyList>())
    {
        return Ok(None);
    }

    let mut lookup_map: HashMap<String, String> = HashMap::new();
    for (key, value) in commands_and_registry(registry_map)? {
        let key = key.str()?.to_string_lossy().into_owned();
        let value = value.str()?.to_string_lossy().into_owned();
        lookup_map.insert(key, value);
    }

    let mut allowed: Vec<String> = Vec::new();
    for item in pattern_types.try_iter()? {
        let item = item?.str()?.to_string_lossy().into_owned();
        allowed.push(item);
    }

    let output = PyList::empty(py);
    for command in commands.try_iter()? {
        let command = command?;
        let command = command.cast::<PyDict>()?;
        let Some(parts) = command_parts(py, &command)? else {
            output.append(py.None())?;
            continue;
        };
        match classify_one(&parts, &lookup_map, &allowed) {
            Some(matched) => {
                let row = PyList::empty(py);
                for value in matched {
                    row.append(value)?;
                }
                output.append(row)?;
            }
            None => output.append(py.None())?,
        }
    }
    Ok(Some(output.into()))
}

fn commands_and_registry<'py>(
    registry_map: &Bound<'py, PyAny>,
) -> PyResult<Vec<(Bound<'py, PyString>, Bound<'py, PyString>)>> {
    let py = registry_map.py();
    let string_type = py.get_type::<PyString>();
    let mut pairs = Vec::new();
    for (key, value) in registry_map.cast::<PyDict>()?.iter() {
        if !key.get_type().is(&string_type) || !value.get_type().is(&string_type) {
            continue;
        }
        pairs.push((key.cast::<PyString>()?.clone(), value.cast::<PyString>()?.clone()));
    }
    Ok(pairs)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn normalize(value: &str) -> String {
        normalize_key(value).unwrap()
    }

    fn registry() -> HashMap<String, String> {
        HashMap::from([(normalize("AddLabware"), "load_labware".to_owned())])
    }

    fn pattern_types() -> Vec<String> {
        vec!["load_labware".to_owned(), "wash".to_owned()]
    }

    fn parts(command_type: &str, name: &str) -> CommandParts {
        [
            command_type.to_owned(),
            String::new(),
            String::new(),
            name.to_owned(),
            json_fields(&[]),
        ]
    }

    #[test]
    fn substring_rules_keep_python_append_order() {
        let haystack = "aspirate dispense mix wash prompt confirm worklist gripper initialize";
        assert_eq!(
            rule_hits(haystack),
            vec![
                "aspirate",
                "dispense",
                "mix",
                "wash",
                "prompt_user",
                "read_worklist",
                "move_plate",
                "initialize_device"
            ]
        );
    }

    #[test]
    fn tip_and_loop_rules_need_every_half() {
        assert_eq!(rule_hits("pick up tip"), vec!["pick_up_tips"]);
        assert_eq!(rule_hits("pick up"), Vec::<String>::new());
        assert_eq!(rule_hits("drop tip"), vec!["drop_tips"]);
        assert_eq!(rule_hits("loop well"), vec!["loop_over_wells"]);
        assert_eq!(rule_hits("loop only"), Vec::<String>::new());
    }

    #[test]
    fn json_fields_matches_python_dumps() {
        let fields = vec![
            ("b".to_owned(), "2".to_owned()),
            ("a".to_owned(), "1".to_owned()),
        ];
        assert_eq!(json_fields(&fields), r#"{"a": "1", "b": "2"}"#);
        assert_eq!(json_fields(&[]), "{}");
        assert_eq!(
            json_fields(&[("k".to_owned(), "a\"b".to_owned())]),
            r#"{"k": "a\"b"}"#
        );
        assert_eq!(
            json_fields(&[("k".to_owned(), "line\nbreak".to_owned())]),
            r#"{"k": "line\nbreak"}"#
        );
    }

    #[test]
    fn lookup_keys_matches_python_candidates() {
        let keys = lookup_keys("Runner.AddLabwareDataV1").unwrap();
        assert_eq!(keys[0], normalize("Runner.AddLabwareDataV1"));
        assert!(keys.contains(&normalize("AddLabwareDataV1")));
        assert!(keys.contains(&normalize("AddLabwareCommand")));
        assert_eq!(lookup_keys("").unwrap(), Vec::<String>::new());
        assert_eq!(lookup_keys("Straße Runner"), None);
    }

    #[test]
    fn python_strip_covers_the_c0_separators() {
        assert_eq!(python_strip("\u{001c}AddLabware\u{001f}"), "AddLabware");
        assert_eq!(lookup_keys("  AddLabware  ").unwrap().len(), 1);
    }

    #[test]
    fn registry_match_wins_over_substrings() {
        assert_eq!(
            classify_one(&parts("AddLabware", ""), &registry(), &pattern_types()),
            Some(vec!["load_labware".to_owned()])
        );
    }

    #[test]
    fn registry_match_outside_pattern_types_falls_to_rules() {
        let mut registry_map = registry();
        registry_map.insert(normalize("Wash"), "station_wash".to_owned());
        assert_eq!(
            classify_one(&parts("Wash", ""), &registry_map, &pattern_types()),
            Some(vec!["wash".to_owned()])
        );
    }

    #[test]
    fn unstable_registry_candidates_fall_back_to_python() {
        let mut registry_map = HashMap::new();
        registry_map.insert(normalize("AddLabwareDataV1"), "load_labware".to_owned());
        registry_map.insert(normalize("AddLabwareCommand"), "wash".to_owned());
        assert_eq!(
            classify_one(&parts("AddLabwareDataV1", ""), &registry_map, &pattern_types()),
            None
        );
    }

    #[test]
    fn non_ascii_command_falls_back_to_python() {
        assert_eq!(
            classify_one(&parts("Spülen", ""), &registry(), &pattern_types()),
            None
        );
    }
}
