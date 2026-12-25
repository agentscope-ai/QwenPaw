//! The owning plugin is the only client. Its inherited pipes are the entire IPC surface.
mod capture;
mod event_stream;
mod event_stream_native;
mod event_stream_recorder;
mod staging;

use serde_json::{json, Value};
use std::io::{self, Read, Write};
use std::path::PathBuf;
use std::sync::Arc;

const PROTOCOL_VERSION: u64 = 2;
const MAX_FRAME: usize = 64 * 1024;

fn reply(output: &mut impl Write, value: Value) -> io::Result<()> {
    let bytes = serde_json::to_vec(&value)?;
    output.write_all(&(bytes.len() as u32).to_le_bytes())?;
    output.write_all(&bytes)?;
    output.flush()
}

fn serve(root: PathBuf) -> Result<(), String> {
    let staging = Arc::new(staging::StagingStore::prepare(&root)?);
    let recorder = event_stream_recorder::EventStreamRecorder::prepare(staging);
    let mut session = event_stream::EventStreamConnection::new(Arc::clone(&recorder));
    let mut input = io::stdin().lock();
    let mut output = io::stdout().lock();
    reply(
        &mut output,
        json!({"protocol_version": PROTOCOL_VERSION,
        "event_stream": 1, "available": recorder.is_available(),
        "artifact_root": recorder.artifact_root()}),
    )
    .map_err(|e| e.to_string())?;
    loop {
        let mut header = [0; 4];
        if let Err(e) = input.read_exact(&mut header) {
            if e.kind() == io::ErrorKind::UnexpectedEof {
                return Ok(());
            }
            return Err(e.to_string());
        }
        let size = u32::from_le_bytes(header) as usize;
        if size == 0 || size > MAX_FRAME {
            return Err("invalid frame length".into());
        }
        let mut bytes = vec![0; size];
        input.read_exact(&mut bytes).map_err(|e| e.to_string())?;
        let message: Value = serde_json::from_slice(&bytes).map_err(|e| e.to_string())?;
        let id = &message["request_id"];
        let response = match session.dispatch(&message) {
            Ok(result) => json!({"request_id": id, "result": result}),
            Err((code, detail)) => {
                json!({"request_id": id, "error": {"code": code, "message": detail}})
            }
        };
        reply(&mut output, response).map_err(|e| e.to_string())?;
    }
}

#[no_mangle]
pub extern "C" fn qwenpaw_recorder_serve() -> i32 {
    let Some(root) = std::env::args_os()
        .nth(1)
        .map(PathBuf::from)
        .filter(|p| p.is_absolute())
    else {
        eprintln!("Expected the absolute plugin staging directory");
        return 2;
    };
    match serve(root) {
        Ok(()) => 0,
        Err(error) => {
            eprintln!("Recorder: {error}");
            1
        }
    }
}
