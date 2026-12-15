use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use quick_xml::events::{BytesStart, Event};
use quick_xml::name::ResolveResult;
use quick_xml::reader::NsReader;
use rayon::prelude::*;
use regex::{Regex, RegexBuilder};
use std::fs::File;
use std::io::Read;
use std::path::Path;
use std::sync::LazyLock;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Tag {
    Payload,
    PayloadData,
    ComponentTemplate,
    ObjectName,
    Guid,
    Dimension,
    X,
    Y,
    Z,
    FunctionalGroup,
    Arrangements,
    ArrangementTemplate,
    SitesInX,
    SitesInY,
    SitesInZ,
    Pipettable,
    XNumberOfWells,
    YNumberOfWells,
    Other,
}

impl Tag {
    fn from_local_name(name: &[u8]) -> Self {
        match name {
            b"Payload" => Self::Payload,
            b"PayloadData" => Self::PayloadData,
            b"CarrierOrLabwareTemplate" => Self::ComponentTemplate,
            b"ObjectName" => Self::ObjectName,
            b"GUID" => Self::Guid,
            b"Dimension" => Self::Dimension,
            b"X" => Self::X,
            b"Y" => Self::Y,
            b"Z" => Self::Z,
            b"FunctionalGroup" => Self::FunctionalGroup,
            b"Arrangements" => Self::Arrangements,
            b"ArrangementTemplate" => Self::ArrangementTemplate,
            b"SitesInX" => Self::SitesInX,
            b"SitesInY" => Self::SitesInY,
            b"SitesInZ" => Self::SitesInZ,
            b"Pipettable" => Self::Pipettable,
            b"XNumberOfWells" => Self::XNumberOfWells,
            b"YNumberOfWells" => Self::YNumberOfWells,
            _ => Self::Other,
        }
    }
}

#[derive(Debug)]
struct Node {
    tag: Tag,
    parent: Option<usize>,
    depth: usize,
    end: usize,
    text: String,
    has_child: bool,
}

#[derive(Debug)]
struct ComponentMetadata {
    guid: Option<String>,
    name: Option<String>,
    functional_group: Option<String>,
    dimension_axes: Vec<(String, String)>,
    arrangement_site_counts: Option<[Option<String>; 3]>,
    pipettable_wells: Option<[Option<String>; 2]>,
}

fn validate_resolved_name(resolved: ResolveResult<'_>, local_name: &[u8]) -> Option<()> {
    match resolved {
        ResolveResult::Unbound => {}
        ResolveResult::Bound(namespace) => {
            std::str::from_utf8(namespace.as_ref()).ok()?;
        }
        ResolveResult::Unknown(_) => return None,
    }
    std::str::from_utf8(local_name).ok()?;
    Some(())
}

fn validate_start(start: &BytesStart<'_>, reader: &NsReader<&[u8]>) -> Option<Tag> {
    for attribute in start.attributes().with_checks(true) {
        let attribute = attribute.ok()?;
        let decoded = reader.decoder().decode(attribute.value.as_ref()).ok()?;
        let normalized = decoded
            .replace("\r\n", "\n")
            .replace('\r', "\n")
            .replace(['\n', '\t'], " ");
        let value = quick_xml::escape::unescape(&normalized).ok()?;
        super::validate_xml10_chars(value.as_ref()).ok()?;

        let raw_name = attribute.key.as_ref();
        if raw_name != b"xmlns" && !raw_name.starts_with(b"xmlns:") {
            let (namespace, local) = reader.resolver().resolve_attribute(attribute.key);
            super::expanded_name(namespace, local.as_ref()).ok()?;
        }
    }
    Some(Tag::from_local_name(start.local_name().as_ref()))
}

fn push_node(
    nodes: &mut Vec<Node>,
    stack: &mut Vec<usize>,
    root: &mut Option<usize>,
    tag: Tag,
    max_depth: usize,
    empty: bool,
) -> Option<()> {
    if stack.len() >= max_depth {
        return None;
    }
    let parent = stack.last().copied();
    if parent.is_none() && root.is_some() {
        return None;
    }
    if let Some(parent_index) = parent {
        nodes[parent_index].has_child = true;
    }
    let index = nodes.len();
    nodes.push(Node {
        tag,
        parent,
        depth: stack.len(),
        end: index,
        text: String::new(),
        has_child: false,
    });
    if parent.is_none() {
        *root = Some(index);
    }
    if !empty {
        stack.push(index);
    }
    Some(())
}

fn append_text(nodes: &mut [Node], stack: &[usize], value: &str) -> Option<()> {
    super::validate_xml10_chars(value).ok()?;
    if let Some(index) = stack.last() {
        if !nodes[*index].has_child {
            nodes[*index].text.push_str(value);
        }
        return Some(());
    }
    value
        .chars()
        .all(|character| matches!(character, ' ' | '\t' | '\n' | '\r'))
        .then_some(())
}

fn find_first(nodes: &[Node], start: usize, tag: Tag) -> Option<usize> {
    let node = nodes.get(start)?;
    let mut result = None;
    let mut result_depth = usize::MAX;
    for (index, candidate) in nodes.iter().enumerate().take(node.end + 1).skip(start) {
        if candidate.tag == tag && candidate.depth < result_depth {
            result = Some(index);
            result_depth = candidate.depth;
        }
    }
    result
}

fn find_direct(nodes: &[Node], start: usize, tag: Tag) -> Option<usize> {
    let node = nodes.get(start)?;
    let end = node.end.min(nodes.len().saturating_sub(1));
    (start.saturating_add(1)..=end)
        .find(|index| nodes[*index].parent == Some(start) && nodes[*index].tag == tag)
}

fn clean_text(nodes: &[Node], start: usize, tag: Tag) -> Option<String> {
    let text = &nodes.get(find_first(nodes, start, tag)?)?.text;
    let trimmed = text.trim();
    (!trimmed.is_empty()).then(|| trimmed.to_owned())
}

fn component_metadata(data: &[u8], max_depth: usize) -> Option<ComponentMetadata> {
    let mut reader = NsReader::from_reader(data);
    let mut buffer = Vec::new();
    let mut nodes = Vec::new();
    let mut stack = Vec::new();
    let mut root = None;

    loop {
        let (resolved, event) = reader.read_resolved_event_into(&mut buffer).ok()?;
        match event {
            Event::Start(start) => {
                validate_resolved_name(resolved, start.local_name().as_ref())?;
                let start = start.into_owned();
                let tag = validate_start(&start, &reader)?;
                push_node(&mut nodes, &mut stack, &mut root, tag, max_depth, false)?;
            }
            Event::Empty(start) => {
                validate_resolved_name(resolved, start.local_name().as_ref())?;
                let start = start.into_owned();
                let tag = validate_start(&start, &reader)?;
                push_node(&mut nodes, &mut stack, &mut root, tag, max_depth, true)?;
            }
            Event::End(_) => {
                let index = stack.pop()?;
                nodes[index].end = nodes.len().saturating_sub(1);
            }
            Event::Text(text) => {
                let value = text.xml_content().ok()?;
                append_text(&mut nodes, &stack, value.as_ref())?;
            }
            Event::CData(text) => {
                let value = text.xml_content().ok()?;
                append_text(&mut nodes, &stack, value.as_ref())?;
            }
            Event::GeneralRef(reference) => {
                let value = super::append_reference(&reference).ok()?;
                append_text(&mut nodes, &stack, &value)?;
            }
            Event::Comment(comment) => {
                let value = comment.xml_content().ok()?;
                super::validate_xml10_chars(value.as_ref()).ok()?;
            }
            Event::Decl(_) => {}
            Event::DocType(_) | Event::PI(_) => return None,
            Event::Eof => break,
        }
        buffer.clear();
    }

    if !stack.is_empty() {
        return None;
    }
    let document = root?;
    let payload = find_first(&nodes, document, Tag::Payload)?;
    let payload_data = find_first(&nodes, payload, Tag::PayloadData)?;
    let template = find_first(&nodes, payload_data, Tag::ComponentTemplate)?;

    let dimension_axes = find_direct(&nodes, template, Tag::Dimension)
        .map(|dimension| {
            nodes
                .iter()
                .enumerate()
                .take(nodes[dimension].end + 1)
                .skip(dimension + 1)
                .filter(|(_, node)| node.parent == Some(dimension))
                .filter_map(|(_, node)| {
                    let axis = match node.tag {
                        Tag::X => "X",
                        Tag::Y => "Y",
                        Tag::Z => "Z",
                        _ => return None,
                    };
                    Some((axis.to_owned(), node.text.clone()))
                })
                .collect()
        })
        .unwrap_or_default();

    let arrangement_site_counts = find_first(&nodes, template, Tag::Arrangements)
        .and_then(|arrangements| find_first(&nodes, arrangements, Tag::ArrangementTemplate))
        .map(|arrangement| {
            [
                clean_text(&nodes, arrangement, Tag::SitesInX),
                clean_text(&nodes, arrangement, Tag::SitesInY),
                clean_text(&nodes, arrangement, Tag::SitesInZ),
            ]
        });
    let pipettable_wells = find_first(&nodes, template, Tag::Pipettable).map(|pipettable| {
        [
            clean_text(&nodes, pipettable, Tag::XNumberOfWells),
            clean_text(&nodes, pipettable, Tag::YNumberOfWells),
        ]
    });

    Some(ComponentMetadata {
        guid: clean_text(&nodes, template, Tag::Guid),
        name: clean_text(&nodes, payload, Tag::ObjectName),
        functional_group: clean_text(&nodes, template, Tag::FunctionalGroup),
        dimension_axes,
        arrangement_site_counts,
        pipettable_wells,
    })
}

fn read_component_metadata(
    path: &str,
    max_bytes: usize,
    max_depth: usize,
) -> Option<ComponentMetadata> {
    let mut file = File::open(Path::new(path)).ok()?;
    let mut data = Vec::new();
    file.by_ref()
        .take(max_bytes.saturating_add(1) as u64)
        .read_to_end(&mut data)
        .ok()?;
    if data.len() > max_bytes {
        return None;
    }
    component_metadata(&data, max_depth)
}

struct CategoryPatterns {
    magnet: Vec<Regex>,
    adapter: Vec<Regex>,
    negative_adapter: Vec<Regex>,
    waste: Vec<Regex>,
    wash: Vec<Regex>,
    hotel: Vec<Regex>,
    tip_box: Vec<Regex>,
    tube_rack: Vec<Regex>,
    plate: Vec<Regex>,
    trough: Vec<Regex>,
    structural_carrier: Vec<Regex>,
}

impl CategoryPatterns {
    fn new() -> Self {
        Self {
            magnet: compile_patterns(&[r"\bmagnet\b", r"magniflex"]),
            adapter: compile_patterns(&[r"\badapter\b", r"\beva\b"]),
            negative_adapter: compile_patterns(&[r"adapter\s*nest", r"adapter\s*segment"]),
            waste: compile_patterns(&[r"waste\s*chute", r"waste\s*trough"]),
            wash: compile_patterns(&[r"wash\s*station", r"wash.*cleaner", r"\bwash\b"]),
            hotel: compile_patterns(&[r"\bhotel\b", r"\bstack\d", r"passive\s*stack"]),
            tip_box: compile_patterns(&[
                r"\bbox\b",
                r"\bditi\b",
                r"mca96.*ul",
                r"mca384.*ul",
                r"fca,?\s*\d+ul",
                r"filtered",
                r"nested",
            ]),
            tube_rack: compile_patterns(&[
                r"eppendorf",
                r"falcon",
                r"cryo",
                r"\btube\b",
                r"vacutainer",
            ]),
            plate: compile_patterns(&[r"\d+\s*well", r"\bpcr\b", r"microplate"]),
            trough: compile_patterns(&[r"\btrough\b", r"\breservoir\b"]),
            structural_carrier: compile_patterns(&[
                r"\brunner\b",
                r"\bdownholder\b",
                r"\bstand\b",
                r"\bholder\b",
            ]),
        }
    }
}

static CATEGORY_PATTERNS: LazyLock<CategoryPatterns> = LazyLock::new(CategoryPatterns::new);

fn compile_patterns(patterns: &[&str]) -> Vec<Regex> {
    patterns
        .iter()
        .map(|pattern| {
            RegexBuilder::new(pattern)
                .case_insensitive(true)
                .build()
                .expect("static catalog category pattern is valid")
        })
        .collect()
}

fn matches_any(text: &str, patterns: &[Regex]) -> bool {
    patterns.iter().any(|pattern| pattern.is_match(text))
}

fn category_patterns() -> &'static CategoryPatterns {
    &CATEGORY_PATTERNS
}

fn category_for_functional_group(functional_group: &str) -> Option<&'static str> {
    match functional_group {
        "Labware.Microplate" | "Labware.Deep Well" => Some("plate"),
        "Labware.MCA96 DiTi"
        | "Labware.MCA96 Adapter DiTi"
        | "Labware.MCA384 DiTi"
        | "Labware.MCA384 Adapter DiTi"
        | "Labware.FCA DiTi" => Some("tip_box"),
        "Labware.Trough" => Some("trough"),
        "Labware.Wash and Waste" => Some("wash_or_waste"),
        "Labware.Tube" => Some("tube_rack"),
        "Labware.Miscellaneous" => Some("fixed_deck"),
        "Carrier.Hotel" => Some("hotel"),
        "Carrier.Nest"
        | "Carrier.Deck Segment"
        | "Carrier.Grid Segment"
        | "Carrier.Base Unit"
        | "Carrier.Device"
        | "Carrier.Miscellaneous" => Some("fixed_deck"),
        _ => None,
    }
}

#[pyfunction]
pub fn infer_component_category(
    name: String,
    functional_group: Option<String>,
    dim_z_mm: Option<f64>,
    has_pipettable: bool,
    sites_in_x: Option<i64>,
    sites_in_y: Option<i64>,
) -> String {
    let trimmed_name = name.trim();
    if [
        "lv_alpaqua_a000350",
        "lv_alpaqua_a000350_1",
        "lv_alpaqua_384",
        "24 magnet plate",
    ]
    .iter()
    .any(|override_name| trimmed_name.eq_ignore_ascii_case(override_name))
    {
        return "magnet_rack".to_owned();
    }

    let functional_group = functional_group.as_deref().unwrap_or("").trim();
    let patterns = category_patterns();
    if matches_any(&name, &patterns.adapter)
        && !matches_any(&name, &patterns.negative_adapter)
        && dim_z_mm.is_some_and(|height| height < 30.0)
    {
        return "adapter".to_owned();
    }
    if matches_any(&name, &patterns.waste) {
        return "waste_chute".to_owned();
    }
    if matches_any(&name, &patterns.wash) {
        return "wash_station".to_owned();
    }
    if matches_any(&name, &patterns.tube_rack) {
        return "tube_rack".to_owned();
    }

    if functional_group.starts_with("Carrier.") {
        return category_for_functional_group(functional_group)
            .unwrap_or("fixed_deck")
            .to_owned();
    }

    if matches_any(&name, &patterns.magnet) {
        return "magnet_rack".to_owned();
    }
    if let Some(category) = category_for_functional_group(functional_group) {
        if category == "wash_or_waste" {
            return if name.to_lowercase().contains("waste") {
                "waste_chute".to_owned()
            } else {
                "wash_station".to_owned()
            };
        }
        return category.to_owned();
    }

    if matches_any(&name, &patterns.waste) {
        return "waste_chute".to_owned();
    }
    if matches_any(&name, &patterns.wash) {
        return "wash_station".to_owned();
    }
    if matches_any(&name, &patterns.hotel) {
        return "hotel".to_owned();
    }

    let has_plate_grid = matches!(
        (sites_in_x, sites_in_y),
        (Some(12), Some(8)) | (Some(8), Some(12)) | (Some(24), Some(16)) | (Some(16), Some(24))
    );
    if matches_any(&name, &patterns.tip_box) && has_plate_grid {
        return "tip_box".to_owned();
    }
    if matches_any(&name, &patterns.tube_rack) {
        return "tube_rack".to_owned();
    }
    if matches_any(&name, &patterns.structural_carrier) {
        return "fixed_deck".to_owned();
    }
    if matches_any(&name, &patterns.plate) && has_pipettable {
        return "plate".to_owned();
    }
    if matches_any(&name, &patterns.trough) {
        return "trough".to_owned();
    }
    "fixed_deck".to_owned()
}

#[pyfunction]
pub fn catalog_component_index_metadata(
    py: Python<'_>,
    paths: Vec<String>,
    max_bytes: i64,
    max_depth: i64,
) -> PyResult<Bound<'_, PyList>> {
    let max_bytes = usize::try_from(max_bytes)
        .map_err(|_| PyValueError::new_err("max_bytes must be non-negative"))?;
    let max_depth = usize::try_from(max_depth)
        .map_err(|_| PyValueError::new_err("max_depth must be non-negative"))?;
    let rows = paths
        .par_iter()
        .map(|path| read_component_metadata(path, max_bytes, max_depth))
        .collect::<Vec<_>>();
    let result = PyList::empty(py);
    for metadata in rows {
        let Some(metadata) = metadata else {
            result.append(py.None())?;
            continue;
        };
        let record = PyDict::new(py);
        record.set_item("guid", metadata.guid.as_deref())?;
        record.set_item("name", metadata.name.as_deref())?;
        record.set_item("functional_group", metadata.functional_group.as_deref())?;

        let axes = PyList::empty(py);
        for (axis, value) in metadata.dimension_axes {
            axes.append((axis, value))?;
        }
        record.set_item("dimension_axes", axes)?;

        if let Some(values) = metadata.arrangement_site_counts {
            let sites = PyList::empty(py);
            for value in values {
                sites.append(value.as_deref())?;
            }
            record.set_item("arrangement_site_counts", sites)?;
        } else {
            record.set_item("arrangement_site_counts", py.None())?;
        }

        if let Some(values) = metadata.pipettable_wells {
            let wells = PyList::empty(py);
            for value in values {
                wells.append(value.as_deref())?;
            }
            record.set_item("pipettable_wells", wells)?;
        } else {
            record.set_item("pipettable_wells", py.None())?;
        }
        result.append(record)?;
    }
    Ok(result)
}
