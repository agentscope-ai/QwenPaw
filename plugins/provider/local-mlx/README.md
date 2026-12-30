# QwenPaw Local MLX

Standalone provider plugin for running local chat models with MLX on Apple
Silicon Macs (macOS 14 or newer).

The plugin owns its `mlx-lm` virtual environment, recommended and custom
Hugging Face model downloads, server lifecycle and management page. It is
independent of the `local-llamacpp` plugin, so each engine has its own
dependencies, runtime and configuration.

Install and enable the plugin from Plugin Manager, then open
**Settings → QwenPaw Local MLX** to install the runtime and manage models.
