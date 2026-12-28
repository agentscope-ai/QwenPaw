# -*- coding: utf-8 -*-
"""QwenPaw conversation semantics for the embedded ReMe extractor."""

from agentscope.message import Msg, TextBlock
from reme.steps.evolve.auto_memory import AutoMemoryStep

from ..context.scroll.serialize import authored_segments, strip_headline


class QwenPawAutoMemoryStep(AutoMemoryStep):
    """Expand authored corrections only for extraction, leaving archives intact."""

    def _format_history(self, messages: list[Msg]) -> str:
        history = []
        for message in messages:
            for segment in authored_segments(message):
                if segment.role == "assistant":
                    blocks = [
                        block.model_copy(
                            update={"text": strip_headline(block.text) or ""},
                        )
                        if isinstance(block, TextBlock)
                        else block
                        for block in segment.content
                    ]
                    segment = segment.model_copy(update={"content": blocks})
                history.append(segment)
        return super()._format_history(history)
