use anyhow::Result;
use reqwest::Client;
use serde_json::{json, Value};
use std::path::PathBuf;
use std::time::Duration;

use crate::client::{call_llm, ClientError, Reply};
use crate::trace::TraceWriter;
use crate::tools;

pub struct Options {
    pub base_url: String,
    pub scenario: String,
    pub model: String,
    pub prompt: String,
    pub root: PathBuf,
    pub max_turns: usize,
    pub max_retries: usize,
    pub max_context_bytes: usize,
    pub run_id: String,
}

fn trim_context(
    messages: &mut Vec<Value>,
    max_bytes: usize,
    trace: &TraceWriter,
    index: usize,
) -> Result<()> {
    while serde_json::to_string(messages)?.len() > max_bytes && messages.len() > 2 {
        messages.remove(1);
        trace.emit("harness", "harness_error", json!({
            "request_index": index,
            "kind": "context_trimmed",
            "detail": "dropped oldest message"
        }))?;
    }
    Ok(())
}

pub async fn run(opts: &Options, trace: &TraceWriter) -> Result<String> {
    let client = Client::new();
    let mut messages = vec![json!({"role": "user", "content": opts.prompt})];
    let mut index = 0usize;
    let mut outcome = "max_turns_reached".to_string();

    for _turn in 0..opts.max_turns {
        trim_context(&mut messages, opts.max_context_bytes, trace, index)?;
        let payload = json!({
            "model": opts.model,
            "messages": messages,
            "tools": tools::schemas(),
            "stream": true,
        });

        let mut reply: Option<Reply> = None;
        for attempt in 0..=opts.max_retries {
            match call_llm(&client, &opts.base_url, &payload).await {
                Ok(parsed) => {
                    reply = Some(parsed);
                    break;
                }
                Err(ClientError::HttpStatus { status, retry_after }) => {
                    trace.emit("harness", "harness_error", json!({
                        "request_index": index,
                        "kind": "http_error",
                        "status": status,
                        "attempt": attempt
                    }))?;
                    if attempt < opts.max_retries {
                        tokio::time::sleep(Duration::from_secs_f64(retry_after)).await;
                        continue;
                    }
                    outcome = format!("http_{}", status);
                    break;
                }
                Err(ClientError::Other(err)) => return Err(err),
            }
        }
        let reply = match reply {
            Some(reply) => reply,
            None => break,
        };

        if reply.truncated {
            trace.emit("harness", "harness_error", json!({
                "request_index": index,
                "kind": "truncated_stream",
                "detail": "no finish_reason or [DONE]"
            }))?;
            // OpenCode 2.7.0 replays a clean system+user request instead of
            // appending a retry message, does not execute the partial call,
            // and waits ~2s before retrying. Reconstruct all three behaviors.
            tokio::time::sleep(Duration::from_secs(2)).await;
            index += 1;
            continue;
        }

        let mut assistant = json!({
            "role": "assistant",
            "content": if reply.content.is_empty() { Value::Null } else { json!(reply.content) }
        });
        if !reply.tool_calls.is_empty() {
            let calls: Vec<Value> = reply
                .tool_calls
                .iter()
                .map(|tc| json!({
                    "id": tc.id,
                    "type": "function",
                    "function": {"name": tc.name, "arguments": tc.arguments}
                }))
                .collect();
            assistant["tool_calls"] = json!(calls);
        }
        messages.push(assistant);

        if reply.tool_calls.is_empty() {
            outcome = "completed".to_string();
            break;
        }

        for tc in &reply.tool_calls {
            let tool_result = match serde_json::from_str::<Value>(&tc.arguments) {
                Err(err) => {
                    trace.emit("harness", "tool_exec", json!({
                        "request_index": index,
                        "tool": tc.name,
                        "ok": false,
                        "parse_error": true
                    }))?;
                    format!("Error: malformed tool arguments JSON: {}", err)
                }
                Ok(args) => match tools::execute(&tc.name, &args, &opts.root).await {
                    Ok(text) => {
                        trace.emit("harness", "tool_exec", json!({
                            "request_index": index,
                            "tool": tc.name,
                            "ok": true,
                            "parse_error": false
                        }))?;
                        text
                    }
                    Err(err) => {
                        trace.emit("harness", "tool_exec", json!({
                            "request_index": index,
                            "tool": tc.name,
                            "ok": false,
                            "parse_error": false,
                            "error": err
                        }))?;
                        format!("Error: {}", err)
                    }
                },
            };
            messages.push(json!({
                "role": "tool",
                "tool_call_id": tc.id,
                "content": tool_result
            }));
        }
        index += 1;
    }

    trace.emit("harness", "run_end", json!({
        "run_id": opts.run_id,
        "scenario": opts.scenario,
        "outcome": outcome
    }))?;
    Ok(outcome)
}
