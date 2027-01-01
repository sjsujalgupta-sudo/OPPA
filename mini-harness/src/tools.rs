use serde_json::{json, Value};
use std::path::{Path, PathBuf};
use std::time::Duration;
use tokio::process::Command;
use tokio::time::timeout;

pub fn schemas() -> Vec<Value> {
    vec![
        json!({"type": "function", "function": {
            "name": "read_file",
            "description": "Read a UTF-8 text file inside the workspace.",
            "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
        }}),
        json!({"type": "function", "function": {
            "name": "list_files",
            "description": "List entries in a directory inside the workspace.",
            "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
        }}),
        json!({"type": "function", "function": {
            "name": "grep",
            "description": "Search for a pattern in a file inside the workspace.",
            "parameters": {"type": "object", "properties": {
                "pattern": {"type": "string"}, "path": {"type": "string"}},
                "required": ["pattern", "path"]},
        }}),
        json!({"type": "function", "function": {
            "name": "run_cmd",
            "description": "Run a command with a timeout inside the workspace.",
            "parameters": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
        }}),
    ]
}

fn safe_path(root: &Path, rel: &str) -> Result<PathBuf, String> {
    let root = root.canonicalize().map_err(|e| e.to_string())?;
    let resolved = root.join(rel).canonicalize().map_err(|e| e.to_string())?;
    if resolved != root && !resolved.starts_with(&root) {
        return Err(format!("path escapes workspace: {}", rel));
    }
    Ok(resolved)
}

fn truncate(s: String) -> String {
    const MAX_BYTES: usize = 20_000;
    if s.len() <= MAX_BYTES {
        return s;
    }
    let mut end = MAX_BYTES;
    while !s.is_char_boundary(end) {
        end -= 1;
    }
    s[..end].to_string()
}

pub async fn execute(name: &str, args: &Value, root: &Path) -> Result<String, String> {
    match name {
        "read_file" => {
            let rel = args.get("path").and_then(Value::as_str).ok_or("missing path")?;
            let path = safe_path(root, rel)?;
            let content = std::fs::read_to_string(path).map_err(|e| e.to_string())?;
            Ok(truncate(content))
        }
        "list_files" => {
            let rel = args.get("path").and_then(Value::as_str).unwrap_or(".");
            let path = safe_path(root, rel)?;
            let mut names = Vec::new();
            for entry in std::fs::read_dir(path).map_err(|e| e.to_string())? {
                let entry = entry.map_err(|e| e.to_string())?;
                names.push(entry.file_name().to_string_lossy().to_string());
            }
            names.sort();
            Ok(names.join("\n"))
        }
        "grep" => {
            let rel = args.get("path").and_then(Value::as_str).ok_or("missing path")?;
            let pattern = args.get("pattern").and_then(Value::as_str).ok_or("missing pattern")?;
            let path = safe_path(root, rel)?;
            let content = std::fs::read_to_string(path).map_err(|e| e.to_string())?;
            let matches: Vec<String> = content
                .lines()
                .enumerate()
                .filter(|(_, line)| line.contains(pattern))
                .map(|(i, line)| format!("{}: {}", i + 1, line))
                .collect();
            Ok(truncate(matches.join("\n")))
        }
        "run_cmd" => {
            let command = args.get("command").and_then(Value::as_str).ok_or("missing command")?;
            // v1 relies on OS-level isolation; containers are out of scope.
            #[cfg(windows)]
            let future = Command::new("cmd")
                .args(["/C", command])
                .current_dir(root)
                .output();
            #[cfg(not(windows))]
            let future = Command::new("sh")
                .args(["-c", command])
                .current_dir(root)
                .output();
            let output = timeout(Duration::from_secs(10), future)
                .await
                .map_err(|_| "command timed out after 10s".to_string())?
                .map_err(|e| e.to_string())?;
            let mut text = String::from_utf8_lossy(&output.stdout).to_string();
            text.push_str(&String::from_utf8_lossy(&output.stderr));
            Ok(truncate(text))
        }
        other => Err(format!("unknown tool: {}", other)),
    }
}
