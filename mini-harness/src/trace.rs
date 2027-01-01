use anyhow::Result;
use chrono::Utc;
use serde_json::{json, Value};
use std::fs::OpenOptions;
use std::io::Write;
use std::path::{Path, PathBuf};

/// Writes OPPA JSONL trace events with the same schema as probe_lab/trace.py.
pub struct TraceWriter {
    path: PathBuf,
}

impl TraceWriter {
    pub fn new(path: impl AsRef<Path>) -> Result<Self> {
        let path = path.as_ref().to_path_buf();
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent)?;
        }
        Ok(Self { path })
    }

    pub fn emit(&self, source: &str, event: &str, data: Value) -> Result<()> {
        let record = json!({
            "ts": Utc::now().to_rfc3339(),
            "source": source,
            "event": event,
            "data": data,
        });
        let mut file = OpenOptions::new().create(true).append(true).open(&self.path)?;
        writeln!(file, "{}", record.to_string())?;
        Ok(())
    }
}
