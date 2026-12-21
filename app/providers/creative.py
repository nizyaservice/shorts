from typing import Protocol

from app.models.render import MixChange, RenderRequest
from app.models.schemas import Concept, Intent, SceneContent, Script


class CreativeProvider(Protocol):
    def concept(self, idea: str, context: dict) -> Concept: ...
    def script(self, concept: Concept, context: dict) -> Script: ...
    def revise_scene(
        self, scene: SceneContent, instruction: str, context: dict
    ) -> SceneContent: ...
    def interpret(self, text: str, context: dict) -> Intent: ...

    def adjust_mix(
        self, text: str, options: RenderRequest, context: dict
    ) -> MixChange: ...
