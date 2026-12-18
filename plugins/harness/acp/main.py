"""Register an ACP agent without launching its process during discovery."""

from qwenpaw.plugins.harnesses import HarnessCapabilities, HarnessSpec


def create(context, settings):
    from .adapter import ACPBackend

    return ACPBackend(context.workspace_id, settings)


class Plugin:
    def register(self, context):
        context.register_harness(
            HarnessSpec(
                id="acp",
                label="ACP",
                create=create,
                capabilities=HarnessCapabilities(
                    session_handoff=True, tool_stream=True
                ),
                instance_settings_keys=("command", "args"),
                config_fields=(
                    {
                        "name": "command",
                        "type": "text",
                        "label": "ACP executable",
                    },
                    {
                        "name": "args",
                        "type": "text",
                        "label": "Arguments (JSON array)",
                        "help": 'For example ["--acp"]. Leave empty for no arguments.',
                    },
                ),
            )
        )


plugin = Plugin()
