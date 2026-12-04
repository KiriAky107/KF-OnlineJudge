from typing import Annotated, Literal

from pydantic import Field, SecretStr, StringConstraints, field_validator, model_validator

from kf_oj.contracts.judging import WireModel

ApiType = Literal["openai_compatible", "custom"]
Endpoint = Annotated[str, StringConstraints(strip_whitespace=True, max_length=512)]
ModelName = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=96, pattern=r"^[^\x00-\x1f\x7f]*$")
]


class AssistantApiSettings(WireModel):
    enabled: bool = False
    api_type: ApiType = "openai_compatible"
    base_url: Endpoint = ""
    model: ModelName = ""
    temperature: Annotated[float, Field(ge=0, le=2)] | None = None
    max_tokens: Annotated[int, Field(ge=16, le=65536)] = 2048
    timeout_seconds: Annotated[int, Field(ge=1, le=120)] = 30

    @model_validator(mode="after")
    def require_enabled_endpoint(self):
        if self.enabled and not (self.base_url and self.model):
            raise ValueError("enabled model requires a URL and model name")
        return self


class SaveAssistantApi(AssistantApiSettings):
    api_key: Annotated[SecretStr, Field(min_length=1, max_length=4096)] | None = None
    clear_api_key: bool = False

    @field_validator("api_key")
    @classmethod
    def valid_bearer(cls, key: SecretStr | None) -> SecretStr | None:
        if key is not None and any(not 33 <= ord(char) <= 126 for char in key.get_secret_value()):
            raise ValueError("invalid model credential")
        return key

    @model_validator(mode="after")
    def one_key_action(self):
        if self.clear_api_key and self.api_key is not None:
            raise ValueError("choose one model credential action")
        return self


class AdminAssistantApi(AssistantApiSettings):
    configured: bool
    has_api_key: bool
    api_key_hint: str | None


class AssistantApiProbe(WireModel):
    status: Literal[
        "connected",
        "unconfigured",
        "blocked",
        "timeout",
        "unreachable",
        "rejected",
        "invalid_response",
    ]
    elapsed_ms: int


class AssistantAvailability(WireModel):
    available: bool
