# Claude Agent • Third-party software

This optional QwenPaw plugin requires the Python package pinned in
[requirements.txt](requirements.txt). The plugin archive contains neither the
SDK nor the CLI. QwenPaw installs the dependency separately when needed.

The [Claude Agent SDK for Python](https://github.com/anthropics/claude-agent-sdk-python/blob/main/LICENSE)
has an MIT license for its library code. The SDK wheel also includes Anthropic’s
proprietary Claude Code CLI, which is subject to separate terms. The plugin
uses the configured executable first, then searches the host PATH and common
installation directories before using the bundled CLI. Selecting a local CLI
does not remove the bundled copy from the SDK installation.

Review the [SDK terms](https://code.claude.com/docs/en/agent-sdk/overview#license-and-terms)
and [Claude Code terms](https://code.claude.com/docs/en/legal-and-compliance)
before installation. Use your own credentials. Your agreement with Anthropic
or your inference provider determines usage charges.
