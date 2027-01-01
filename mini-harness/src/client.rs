use anyhow::Context;
use futures_util::StreamExt;
use reqwest::Client;
use serde_json::Value;

#[derive(Debug)]
pub enum ClientError {
    HttpStatus { status: u16, retry_after: f64 },
    Other(anyhow::Error),
}

impl From<anyhow::Error> for ClientError {
    fn from(err: anyhow::Error) -> Self {
        ClientError::Other(err)
    }
}

#[derive(Debug, Default)]
pub struct ToolCall {
    pub id: String,
    pub name: String,
    pub arguments: String,
}

#[derive(Debug, Default)]
pub struct Reply {
    pub content: String,
    pub tool_calls: Vec<ToolCall>,
    pub finish_reason: Option<String>,
    pub truncated: bool,
}

pub fn parse_sse(body: &str) -> Reply {
    let mut reply = Reply::default();
    let mut done = false;

    for raw_line in body.lines() {
        let line = raw_line.trim_end_matches('\r');
        if !line.starts_with("data: ") {
            continue;
        }
        let payload = &line["data: ".len()..];
        if payload.trim() == "[DONE]" {
            done = true;
            break;
        }
        let chunk: Value = match serde_json::from_str(payload) {
            Ok(value) => value,
            Err(_) => continue,
        };
        let choice = &chunk["choices"][0];
        if let Some(reason) = choice["finish_reason"].as_str() {
            reply.finish_reason = Some(reason.to_string());
        }
        let delta = &choice["delta"];
        if let Some(text) = delta["content"].as_str() {
            reply.content.push_str(text);
        }
        if let Some(calls) = delta["tool_calls"].as_array() {
            for part in calls {
                let index = part["index"].as_u64().unwrap_or(0) as usize;
                if reply.tool_calls.len() <= index {
                    reply.tool_calls.resize_with(index + 1, ToolCall::default);
                }
                let entry = &mut reply.tool_calls[index];
                if let Some(id) = part["id"].as_str() {
                    entry.id = id.to_string();
                }
                let function = &part["function"];
                if let Some(name) = function["name"].as_str() {
                    entry.name = name.to_string();
                }
                if let Some(args) = function["arguments"].as_str() {
                    entry.arguments.push_str(args);
                }
            }
        }
    }

    reply.truncated = !(done || reply.finish_reason.is_some());
    reply
}

pub async fn call_llm(
    client: &Client,
    base_url: &str,
    payload: &Value,
) -> std::result::Result<Reply, ClientError> {
    let url = format!("{}/v1/chat/completions", base_url.trim_end_matches('/'));
    let response = client
        .post(&url)
        .header("Authorization", "Bearer mock-key")
        .json(payload)
        .send()
        .await
        .context("sending completion request")?;

    let status = response.status();
    if matches!(status, reqwest::StatusCode::TOO_MANY_REQUESTS
        | reqwest::StatusCode::INTERNAL_SERVER_ERROR
        | reqwest::StatusCode::BAD_GATEWAY
        | reqwest::StatusCode::SERVICE_UNAVAILABLE)
    {
        let retry_after = response
            .headers()
            .get("retry-after")
            .and_then(|v| v.to_str().ok())
            .and_then(|v| v.parse::<f64>().ok())
            .unwrap_or(0.0);
        // OpenCode 2.7.0 retries after ~2s even when Retry-After: 0 (observed 1.971s).
        // Our reconstruction adopts the same floor so traces are comparable.
        return Err(ClientError::HttpStatus {
            status: status.as_u16(),
            retry_after: retry_after.max(2.0),
        });
    }
    let response = response.error_for_status().context("completion request failed")?;

    let mut body = String::new();
    let mut stream = response.bytes_stream();
    while let Some(chunk) = stream.next().await {
        let chunk = chunk.context("reading stream chunk")?;
        body.push_str(&String::from_utf8_lossy(&chunk));
    }
    Ok(parse_sse(&body))
}
