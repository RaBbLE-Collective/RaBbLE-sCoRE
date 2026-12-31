//! The Observer's UI settings, shared with the Python UI: `$RABBLE_UI_PREFS` or
//! `~/.config/rabble/ui.json` (model, crew, mode, trust, park, park_continue). A bad or missing
//! file reads as defaults; a read-only home never stops the session.

use std::path::{Path, PathBuf};

use serde_json::{json, Value};

pub const MODES: [&str; 4] = ["default", "acceptEdits", "plan", "auto"];
pub const TRUST: [&str; 3] = ["strict", "standard", "trusted"];
pub const PARK_MODES: [&str; 3] = ["auto", "ask", "off"];
/// (label, value): aliases track the newest model of a tier; None is Claude Code's default.
pub const MODELS: [(&str, Option<&str>); 5] = [("default", None), ("opus", Some("opus")), ("sonnet", Some("sonnet")), ("haiku", Some("haiku")), ("fable", Some("fable"))];

/// The picker value of the "more…" row: it opens the full list instead of choosing a model.
pub const MORE: &str = "@more";

/// One model the engine offered (`Models` event); `latest` is the newest of its family.
#[derive(Debug, Clone, PartialEq)]
pub struct ModelRow {
    pub value: String,
    pub label: String,
    pub latest: bool,
}

impl ModelRow {
    pub fn from_json(v: &serde_json::Map<String, Value>) -> Option<ModelRow> {
        let value = v.get("value")?.as_str()?.to_owned();
        let label = v.get("label").and_then(Value::as_str).unwrap_or(&value).to_owned();
        Some(ModelRow { value, label, latest: v.get("latest").and_then(Value::as_bool).unwrap_or(false) })
    }
}

/// Picker rows (label, value) for `/model`. With the engine's list: default, then the newest of each
/// family, then "more…" (when older ones exist); `all` shows every model instead. Without it (an
/// older engine, or before it has spoken) the built-in aliases.
pub fn model_rows(models: &[ModelRow], current: Option<&str>, all: bool) -> Vec<(String, String)> {
    let mark = |v: Option<&str>| if v == current { "* " } else { "  " };
    let mut rows = vec![(format!("{}default", mark(None)), String::new())];
    if models.is_empty() {
        rows.extend(MODELS.iter().filter(|(_, v)| v.is_some()).map(|(l, v)| (format!("{}{l}{}", mark(*v), v.filter(|v| v != l).map(|v| format!("  {v}")).unwrap_or_default()), v.unwrap_or("").to_owned())));
        return rows;
    }
    let shown = models.iter().filter(|m| all || m.latest);
    rows.extend(shown.map(|m| (format!("{}{}{}", mark(Some(&m.value)), m.label, if m.value == m.label { String::new() } else { format!("  {}", m.value) }), m.value.clone())));
    if !all && models.iter().any(|m| !m.latest) {
        rows.push(("  more…".into(), MORE.into()));
    }
    rows
}

pub fn default_path() -> PathBuf {
    match std::env::var_os("RABBLE_UI_PREFS") {
        Some(p) => PathBuf::from(p),
        None => PathBuf::from(std::env::var_os("HOME").unwrap_or_default()).join(".config/rabble/ui.json"),
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct Settings {
    pub model: Option<String>,
    pub crew: bool,
    pub mode: String,
    pub trust: Option<String>,
    pub park: String,
    pub park_continue: bool,
    pub path: Option<PathBuf>,
}

impl Default for Settings {
    fn default() -> Self {
        Settings { model: None, crew: false, mode: "default".into(), trust: None, park: "auto".into(), park_continue: false, path: None }
    }
}

impl Settings {
    pub fn load(path: &Path) -> Settings {
        let mut s = Settings { path: Some(path.to_owned()), ..Default::default() };
        let Some(Value::Object(d)) = std::fs::read_to_string(path).ok().and_then(|t| serde_json::from_str(&t).ok()) else { return s };
        s.model = d.get("model").and_then(Value::as_str).filter(|m| !m.is_empty()).map(str::to_owned);
        s.crew = d.get("crew") == Some(&Value::Bool(true));
        s.trust = d.get("trust").and_then(Value::as_str).filter(|t| TRUST.contains(t)).map(str::to_owned);
        if let Some(m) = d.get("mode").and_then(Value::as_str).filter(|m| MODES.contains(m)) {
            s.mode = m.to_owned();
        }
        if let Some(p) = d.get("park").and_then(Value::as_str).filter(|p| PARK_MODES.contains(p)) {
            s.park = p.to_owned();
        }
        s.park_continue = d.get("park_continue") == Some(&Value::Bool(true));
        s
    }

    pub fn save(&self) {
        let Some(path) = &self.path else { return };
        let body = json!({"model": self.model, "crew": self.crew, "mode": self.mode, "trust": self.trust, "park": self.park, "park_continue": self.park_continue});
        if let Some(dir) = path.parent() {
            let _ = std::fs::create_dir_all(dir);
        }
        // temp + rename: a crash mid-write must not leave half a file for the Python UI to choke on
        let tmp = path.with_extension(format!("json.tmp{}", std::process::id()));
        if std::fs::write(&tmp, serde_json::to_string_pretty(&body).unwrap_or_default() + "\n").is_ok() && std::fs::rename(&tmp, path).is_err() {
            let _ = std::fs::remove_file(&tmp);
        }
    }
}

/// A model served by llama.cpp on this machine (orchestra/local_models.py).
pub fn is_local(model: Option<&str>) -> bool {
    model.is_some_and(|m| m.starts_with("local:"))
}

/// `/model` argument to a model value: a picker label, else whatever was typed (Claude Code
/// rejects what it does not know). `Some(None)` is "clear the override".
pub fn resolve_model(arg: &str, models: &[ModelRow]) -> Option<String> {
    let arg = arg.trim();
    for (label, value) in MODELS {
        if arg.eq_ignore_ascii_case(label) {
            return value.map(str::to_owned);
        }
    }
    // the engine's list: a display label ("Haiku 4.5") or an id, in any case
    if let Some(m) = models.iter().find(|m| arg.eq_ignore_ascii_case(&m.label) || arg.eq_ignore_ascii_case(&m.value)) {
        return Some(m.value.clone());
    }
    Some(arg.to_owned())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn rows_of(json: &str) -> Vec<ModelRow> {
        serde_json::from_str::<Vec<serde_json::Map<String, Value>>>(json).unwrap().iter().filter_map(ModelRow::from_json).collect()
    }

    #[test]
    fn model_rows_show_the_newest_then_more_then_everything() {
        let m = rows_of(r#"[{"value":"haiku","label":"Haiku 5.5","latest":true},{"value":"claude-haiku-4-5-20251001","label":"Haiku 4.5","latest":false},{"value":"claude-fable-5-2","label":"Fable 5.2","latest":true}]"#);
        let main = model_rows(&m, Some("haiku"), false);
        let labels: Vec<&str> = main.iter().map(|(l, _)| l.as_str()).collect();
        assert_eq!(labels, ["  default", "* Haiku 5.5  haiku", "  Fable 5.2  claude-fable-5-2", "  more…"]);
        assert_eq!(main[3].1, MORE);
        let all = model_rows(&m, None, true);
        assert_eq!(all.len(), 4);
        assert!(all.iter().all(|(_, v)| v != MORE) && all[0].0.starts_with("* "));
        // everything is the newest: no "more…" row
        assert_eq!(model_rows(&m[..1], None, false).len(), 2);
    }

    #[test]
    fn model_rows_fall_back_to_the_built_in_aliases() {
        let r = model_rows(&[], Some("opus"), false);
        assert_eq!(r.len(), MODELS.len());
        assert!(r[1].0.starts_with("* opus"), "{r:?}");
    }

    #[test]
    fn settings_roundtrip_and_bad_file() {
        let dir = std::env::temp_dir().join(format!("rt-prefs-{}", std::process::id()));
        let p = dir.join("sub/ui.json");
        let mut s = Settings::load(&p);
        assert_eq!(s, Settings { path: Some(p.clone()), ..Default::default() });
        s.model = Some("opus".into());
        s.crew = true;
        s.mode = "plan".into();
        s.trust = Some("strict".into());
        s.park = "ask".into();
        s.park_continue = true;
        s.save();
        assert_eq!(Settings::load(&p), s);
        let leftovers = std::fs::read_dir(p.parent().unwrap()).unwrap().filter(|e| e.as_ref().unwrap().file_name().to_string_lossy().contains("tmp")).count();
        assert_eq!(leftovers, 0, "the temp file is renamed away");
        std::fs::write(&p, "{not json").unwrap();
        assert_eq!(Settings::load(&p).mode, "default");
        std::fs::write(&p, r#"{"model":"","crew":"yes","mode":"bogus","trust":"nope","park":"x"}"#).unwrap();
        let b = Settings::load(&p);
        assert_eq!((b.model, b.crew, b.mode.as_str(), b.trust, b.park.as_str()), (None, false, "default", None, "auto"));
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn resolve_model_maps_labels_and_passes_ids_through() {
        assert_eq!(resolve_model("default", &[]), None);
        assert_eq!(resolve_model("Opus", &[]), Some("opus".into()));
        assert_eq!(resolve_model("fable", &[]), Some("fable".into()));
        assert_eq!(resolve_model(" claude-x-9 ", &[]), Some("claude-x-9".into()));
        let m = rows_of(r#"[{"value":"claude-haiku-4-5-20251001","label":"Haiku 4.5","latest":false}]"#);
        assert_eq!(resolve_model("haiku 4.5", &m), Some("claude-haiku-4-5-20251001".into()));
        assert_eq!(resolve_model("Claude-Haiku-4-5-20251001", &m), Some("claude-haiku-4-5-20251001".into()));
    }
}
