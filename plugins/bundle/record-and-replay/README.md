# Record & Replay

Install the plugin ZIP in QwenPaw's plugin manager on a Mac running macOS 14 or later. It works with the stock QwenPaw plugin SDK 1.2 and includes **QwenPaw Recorder.app** for Apple Silicon and Intel. The user running QwenPaw needs a logged-in graphical session on that Mac. The macOS permission prompt identifies the app to enable in Privacy & Security.

## Record and create a Skill

1. Open the recording control in the chat header. On first use, grant Input Monitoring and Accessibility when prompted.
2. Start recording, demonstrate the workflow, and stop. The menu-bar recording indicator also has a stop control.
3. Review the event timeline, select the evidence, and enter a goal. The preview identifies the workspace's configured provider and model. Generation requires one-time consent for the selected evidence.
4. Review or edit the generated Skill and approve it. The plugin validates the draft, then the console saves it through QwenPaw's existing workspace Skills API. Running the saved Skill uses the workspace's ordinary tools. Desktop actions during replay require a configured desktop tool, such as Computer Use.

The plugin launches the recorder through macOS LaunchServices so permission grants belong to **QwenPaw Recorder.app**. It exchanges requests and replies over two private pipes whose names are removed after startup. The SDK resource scope supervises the launch and waits for the recorder to exit when its input closes. Disabling the feature, reconfiguring the plugin, or unloading it interrupts an active recording. Recordings remain in their workspace. Record & Replay and Computer Use run independently. The recorder ignores private-source synthesized events, including pointer and keyboard events posted by QwenPaw Computer Use.

Capture stores minimized events, without screenshots, clipboard contents, or typed text. Secure input, loss of permissions, and session interruptions stop capture. Review uses local data. Only the approved evidence is sent to the selected model.

## Build and test

The frontend bundle and universal macOS recorder ship prebuilt. To rebuild the frontend, run these commands in `frontend/`:

```sh
npm ci
npm test
npm run build
```

To rebuild the recorder, install the Xcode command-line tools and Rust on macOS, then run these commands in `native/`:

```sh
rustup target add aarch64-apple-darwin x86_64-apple-darwin
cargo test --locked
bash build.sh
```

The build links Swift and Rust into one universal executable and verifies the signed app bundle. It uses ad-hoc signing by default. Set `CODESIGN_IDENTITY` to use a Developer ID Application identity for distribution.

From the repository root, run the backend tests and create an installable ZIP with the standard packer:

```sh
python -m pytest tests/unit/desktop
python scripts/pack/generate_plugin_metadata.py --only record-and-replay --dist dist/plugins
```

The ZIP is written under `dist/plugins/bundle/record-and-replay/`. The build sources stay in the repository. The installed plugin needs no build tools.
