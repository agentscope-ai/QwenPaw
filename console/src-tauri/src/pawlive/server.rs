use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    io::{self, Read, Write},
    net::Shutdown,
    os::unix::net::UnixStream,
    sync::{
        atomic::{AtomicBool, AtomicU64, Ordering},
        mpsc, Arc,
    },
    thread,
    time::Duration,
};

use super::{local::LocalRuntime, observe::Observation, Command, LiveResult, Runtime};

static STOPPED: AtomicBool = AtomicBool::new(false);

pub(super) fn stopped() -> bool {
    STOPPED.load(Ordering::Acquire)
}

const MAX_FRAME: usize = 4 * 1024 * 1024;

#[derive(Default)]
enum Connection {
    #[default]
    New,
    Input(Observation),
    WindowInput,
    Chat(Box<Runtime>),
    Local(Box<LocalRuntime>),
}

impl Connection {
    fn execute(&mut self, command: Command, version: &Arc<AtomicU64>) -> LiveResult<Value> {
        match (&mut *self, command) {
            (Self::New, Command::BeginLocal { foreground }) => {
                *self = Self::Local(Box::new(LocalRuntime::new(version.clone(), foreground)));
                Ok(json!({"foreground": foreground, "background_fields": true, "fit_width": true}))
            }
            (Self::Local(runtime), command) => runtime.execute(command),
            (_, command) if command.is_local() => Err("invalid_local_mode"),
            (Self::New, Command::BeginInput {}) => {
                let (observation, value) = Observation::begin()?;
                *self = Self::Input(observation);
                Ok(value)
            }
            (Self::Input(observation), Command::ReadInput { seq }) => observation.capture(seq),
            (connection @ (Self::New | Self::WindowInput), Command::ReadWindowInput { source }) => {
                *connection = Self::WindowInput;
                source.capture()
            }
            (Self::WindowInput, _) | (_, Command::ReadWindowInput { .. }) => Err("invalid_input_mode"),
            (Self::Input(_), _) | (_, Command::BeginInput { .. } | Command::ReadInput { .. }) => {
                Err("invalid_input_mode")
            }
            (Self::Chat(runtime), command) => runtime.execute(command),
            (Self::New, command) => {
                let mut runtime = Box::<Runtime>::default();
                let result = runtime.execute(command);
                *self = Self::Chat(runtime);
                result
            }
        }
    }
}

#[derive(Deserialize)]
struct Request {
    id: u64,
    #[serde(flatten)]
    command: Command,
}

#[derive(Default)]
struct Control {
    started: bool,
    local: bool,
}

impl Control {
    // A control frame never reaches the serial command worker.
    fn consume(&mut self, request: &Request, version: &AtomicU64) -> io::Result<bool> {
        if !self.started {
            self.started = true;
            self.local = request.id != 0 && matches!(request.command, Command::BeginLocal { .. });
        }
        match (request.id, &request.command) {
            (0, Command::AdvanceLocal { version: next }) if self.local => {
                version.fetch_max(*next, Ordering::AcqRel);
                Ok(true)
            }
            (0, _) | (_, Command::AdvanceLocal { .. }) => Err(io::ErrorKind::InvalidData.into()),
            _ => Ok(false),
        }
    }
}

fn read_frame(socket: &mut UnixStream) -> io::Result<Request> {
    let mut prefix = [0; 4];
    socket.read_exact(&mut prefix)?;
    let len = u32::from_be_bytes(prefix) as usize;
    if len > MAX_FRAME {
        return Err(io::ErrorKind::InvalidData.into());
    }
    let mut bytes = vec![0; len];
    socket.read_exact(&mut bytes)?;
    Ok(serde_json::from_slice(&bytes)?)
}

fn write_frame(socket: &mut UnixStream, response: Value) -> io::Result<()> {
    let data = serde_json::to_vec(&response)?;
    if data.len() > MAX_FRAME {
        return Err(io::ErrorKind::InvalidData.into());
    }
    socket.write_all(&(data.len() as u32).to_be_bytes())?;
    socket.write_all(&data)
}

pub(crate) fn serve() -> io::Result<()> {
    let path = std::env::args_os()
        .nth(1)
        .ok_or(io::ErrorKind::InvalidInput)?;
    let token =
        std::env::var("QWENPAW_PAWLIVE_CAPABILITY").map_err(|_| io::ErrorKind::PermissionDenied)?;
    let mut socket = UnixStream::connect(path)?;
    socket.set_write_timeout(Some(Duration::from_secs(3)))?;
    write_frame(&mut socket, json!({"protocol":7, "token":token}))?;
    let mut read_socket = socket.try_clone()?;
    let (send, receive) = mpsc::sync_channel(1);
    let version = Arc::new(AtomicU64::new(0));
    let read_version = version.clone();
    thread::spawn(move || {
        let mut control = Control::default();
        while let Ok(request) = read_frame(&mut read_socket) {
            match control.consume(&request, &read_version) {
                Ok(true) => continue,
                Ok(false) => {}
                Err(_) => break,
            }
            if send.try_send(request).is_err() {
                break;
            }
        }
        STOPPED.store(true, Ordering::Release);
        drop(send);
        let _ = read_socket.shutdown(Shutdown::Both);
        // EOF normally drops the SCStream. Bound exit even if an AX call hangs.
        thread::sleep(Duration::from_secs(1));
        std::process::exit(0);
    });
    let mut runtime = Connection::default();
    loop {
        let holding = match &mut runtime {
            Connection::Local(local) => local.poll_hold(),
            _ => false,
        };
        let request = if holding {
            match receive.recv_timeout(Duration::from_millis(50)) {
                Ok(request) => request,
                Err(mpsc::RecvTimeoutError::Timeout) => continue,
                Err(mpsc::RecvTimeoutError::Disconnected) => break,
            }
        } else if let Ok(request) = receive.recv() {
            request
        } else {
            break;
        };
        if stopped() {
            break;
        }
        let Request { id, command } = request;
        let reply = objc2::rc::autoreleasepool(|_| runtime.execute(command, &version));
        let response = match reply {
            Ok(result) => json!({"id":id, "result":result}),
            Err(error) => json!({"id":id, "error":error}),
        };
        write_frame(&mut socket, response)?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn input_connection_cannot_dispatch_chat_commands() {
        let mut connection = Connection::Input(Observation {
            display_id: 1,
            previous: None,
        });
        assert_eq!(
            connection.execute(Command::OpenAndBind {}, &Default::default()),
            Err("invalid_input_mode")
        );
        assert_eq!(
            connection.execute(Command::BeginInput {}, &Default::default()),
            Err("invalid_input_mode")
        );
    }
}

#[cfg(test)]
#[test]
fn local_control_invalidates_before_the_next_dispatch() {
    let version = Arc::new(AtomicU64::new(0));
    let mut control = Control::default();
    let mut connection = Connection::default();
    let (mut reader, mut writer) = UnixStream::pair().unwrap();
    let mut send = |request| {
        write_frame(&mut writer, request).unwrap();
        read_frame(&mut reader).unwrap()
    };
    let begin = send(json!({"id":1,"method":"begin_local","params":{}}));
    assert!(!control.consume(&begin, &version).unwrap());
    connection.execute(begin.command, &version).unwrap();

    let ticket = super::local::Ticket::new(version.clone(), 0);
    let advance = send(json!({"id":0,"method":"advance_local","params":{"version":2}}));
    assert!(control.consume(&advance, &version).unwrap());
    assert_eq!(ticket.check(), Err("stale_action"));
    let older = send(json!({"id":0,"method":"advance_local","params":{"version":1}}));
    assert!(control.consume(&older, &version).unwrap());
    assert_eq!(version.load(Ordering::Acquire), 2);

    let normal = send(json!({"id":2,"method":"open_and_bind","params":{}}));
    assert!(!control.consume(&normal, &version).unwrap());
    assert_eq!(normal.id, 2);
    assert_eq!(connection.execute(normal.command, &version), Err("invalid_local_mode"));
    let stale = send(json!({"id":3,"method":"launch_local","params":{"version":1}}));
    assert_eq!(connection.execute(stale.command, &version), Err("stale_action"));
}
