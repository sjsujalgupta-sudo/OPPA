mod agent;
mod client;
mod tools;
mod trace;

use anyhow::Result;
use clap::Parser;
use serde_json::json;
use std::path::PathBuf;

use agent::Options;
use trace::TraceWriter;

#[derive(Parser)]
#[command(name = "oppa-mini-harness", about = "Independent Rust harness for OPPA probes")]
struct Args {
    #[arg(long, default_value = "http://127.0.0.1:8765")]
    base_url: String,
    #[arg(long, default_value = "happy_tool_call")]
    scenario: String,
    #[arg(long)]
    run_id: Option<String>,
    #[arg(long, default_value = "oppa-mock")]
    model: String,
    #[arg(long, default_value = "Read README.md and summarize it.")]
    prompt: String,
    #[arg(long)]
    root: Option<PathBuf>,
    #[arg(long, default_value_t = 8)]
    max_turns: usize,
    #[arg(long, default_value_t = 3)]
    max_retries: usize,
    #[arg(long, default_value_t = 16000)]
    max_context_bytes: usize,
}

#[tokio::main]
async fn main() -> Result<()> {
    let args = Args::parse();
    let repo_root = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("."));
    let root = args.root.unwrap_or_else(|| repo_root.clone());
    let traces_dir = std::env::var("OPPA_TRACES_DIR")
        .map(PathBuf::from)
        .unwrap_or_else(|_| repo_root.join("traces"));
    let base = args.base_url.trim_end_matches('/');
    let http = reqwest::Client::new();

    let status: serde_json::Value = http
        .get(format!("{}/control/status", base))
        .send()
        .await?
        .json()
        .await?;
    let status_run = status["run_id"].as_str().unwrap_or("").to_string();
    let run_id = args.run_id.unwrap_or_else(|| format!("rs_{}", status_run));
    let reset: serde_json::Value = http
        .post(format!("{}/control/reset", base))
        .json(&json!({
            "scenario": args.scenario,
            "run_id": run_id,
            "profile": "oppa"
        }))
        .send()
        .await?
        .error_for_status()?
        .json()
        .await?;
    anyhow::ensure!(
        reset["run_id"].as_str() == Some(run_id.as_str()),
        "mock reset returned unexpected run_id"
    );

    // /control/reset already emits run_start into this trace.
    let trace_path = traces_dir.join(format!("{}.jsonl", run_id));
    let trace = TraceWriter::new(&trace_path)?;

    let opts = Options {
        base_url: base.to_string(),
        scenario: args.scenario,
        model: args.model,
        prompt: args.prompt,
        root,
        max_turns: args.max_turns,
        max_retries: args.max_retries,
        max_context_bytes: args.max_context_bytes,
        run_id: run_id.clone(),
    };
    let outcome = agent::run(&opts, &trace).await?;
    println!("run={} trace={}", outcome, trace_path.display());
    Ok(())
}
