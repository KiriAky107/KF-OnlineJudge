from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, SecretStr, StringConstraints, field_validator, model_validator

from kf_oj.contracts.assistant_api import Endpoint, SaveAssistantApi
from kf_oj.contracts.judging import WireModel
from kf_oj.contracts.learning_model import ProgressiveHintLevel, ReviewResourceName

McpTransport = Literal["streamable_http", "sse"]
McpToolName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,128}$")]
McpTimeout = Annotated[int, Field(strict=True, ge=1, le=60)]


class BuiltinMcpPolicy(WireModel):
    enabled: bool = True
    timeout_seconds: McpTimeout = 10
    output_limit_kib: Annotated[int, Field(strict=True, ge=1, le=64)] = 16


class AgentPolicy(WireModel):
    max_tool_steps: Annotated[int, Field(strict=True, ge=1, le=12)] = 4
    default_hint_ceiling: ProgressiveHintLevel = "L3"
    system_constraints: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=4000)
    ] = ""


class AgentSettings(AgentPolicy):
    builtin_tools: dict[ReviewResourceName, BuiltinMcpPolicy]


class McpConnection(WireModel):
    transport: McpTransport
    endpoint: Annotated[Endpoint, Field(min_length=1)]
    timeout_seconds: McpTimeout = 10


class McpServerSettings(McpConnection):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=96)]
    enabled: bool = False
    allowed_tools: Annotated[list[McpToolName], Field(max_length=100)] = Field(default_factory=list)

    @field_validator("allowed_tools")
    @classmethod
    def unique_tools(cls, names: list[str]) -> list[str]:
        if len(names) != len(set(names)):
            raise ValueError("duplicate MCP tool name")
        return names


class McpServerView(McpServerSettings):
    id: UUID
    has_bearer_token: bool


class McpCredential(WireModel):
    bearer_token: Annotated[SecretStr, Field(min_length=1, max_length=4096)] | None = None
    clear_bearer_token: bool = False

    @field_validator("bearer_token")
    @classmethod
    def valid_token(cls, token: SecretStr | None) -> SecretStr | None:
        return SaveAssistantApi.valid_credential(token)

    @model_validator(mode="after")
    def one_token_action(self):
        if self.clear_bearer_token and self.bearer_token is not None:
            raise ValueError("choose one MCP credential action")
        return self


class SaveMcpServer(McpServerSettings, McpCredential):
    pass


class TestMcpServer(McpConnection, McpCredential):
    server_id: UUID | None = None


class DiscoveredMcpTool(WireModel):
    name: McpToolName
    description: Annotated[str, Field(max_length=512)] = ""
    read_only: bool


class McpProbe(WireModel):
    status: Literal[
        "connected", "blocked", "timeout", "unreachable", "rejected", "invalid_response"
    ]
    elapsed_ms: int
    tools: list[DiscoveredMcpTool] = Field(default_factory=list)
    truncated: bool = False
