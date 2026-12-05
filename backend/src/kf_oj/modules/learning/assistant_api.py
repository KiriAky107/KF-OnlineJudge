from pydantic import SecretStr

from kf_oj.contracts.assistant_api import (
    AdminAssistantApi,
    AssistantApiProbe,
    AssistantApiSettings,
    SaveAssistantApi,
)
from kf_oj.core.secret_cipher import SecretCipher, SecretCipherUnavailable
from kf_oj.core.settings import Settings
from kf_oj.infra.model_endpoint import model_endpoint, validate_endpoint
from kf_oj.infra.responses_model import ResponsesLearningHint, probe_model
from kf_oj.modules.identity.public import AdministrationPort, Principal
from kf_oj.modules.learning.agent_settings import AgentSettingsService, load_agent_settings
from kf_oj.modules.learning.assistant_api_models import AssistantApiRow


class AssistantKeyReplacementRequired(ValueError):
    pass


class AssistantApi:
    def __init__(self, sessions, settings: Settings):
        self.sessions = sessions
        self.settings = settings
        self.cipher = SecretCipher(settings.learning_model_encryption_key)
        self.agent_settings = AgentSettingsService(sessions, self.cipher)
        self.trusted_endpoint = (
            model_endpoint(settings.learning_model_base_url)
            if settings.learning_model_base_url
            else None
        )

    @staticmethod
    def _endpoint(config: AssistantApiSettings) -> str:
        return model_endpoint(config.base_url, config.protocol, custom=config.api_type == "custom")

    @staticmethod
    def _view(row: AssistantApiRow) -> AdminAssistantApi:
        return AdminAssistantApi(
            configured=row.enabled is not None,
            enabled=bool(row.enabled),
            api_type=row.api_type,
            base_url=row.base_url,
            model=row.model,
            temperature=row.temperature,
            max_tokens=row.max_tokens,
            timeout_seconds=row.timeout_seconds,
            has_api_key=row.api_key_ciphertext is not None,
            api_key_hint="••••••••" if row.api_key_ciphertext is not None else None,
        )

    def _credential(self, row: AssistantApiRow) -> SecretStr | None:
        if row.api_key_ciphertext is None:
            return None
        return SecretStr(self.cipher.decrypt(row.api_key_ciphertext))

    async def admin_settings(
        self,
        administration: AdministrationPort,
        principal: Principal,
        body: SaveAssistantApi | None = None,
    ) -> AdminAssistantApi:
        async with self.sessions.begin() as db:
            await administration.require_super_admin(db, principal)
            row = await db.get(AssistantApiRow, 1, with_for_update=body is not None)
            if body is not None:
                if body.base_url:
                    validate_endpoint(self._endpoint(body), self.trusted_endpoint)
                if body.clear_api_key:
                    row.api_key_ciphertext = None
                elif body.api_key is not None:
                    row.api_key_ciphertext = self.cipher.encrypt(body.api_key)
                elif row.api_key_ciphertext is not None:
                    saved = self._view(row)
                    if (
                        body.base_url != saved.base_url
                        or body.protocol != saved.protocol
                        or self._endpoint(body) != self._endpoint(saved)
                    ):
                        raise AssistantKeyReplacementRequired
                for name, value in body.model_dump(exclude={"api_key", "clear_api_key"}).items():
                    setattr(row, name, value)
            return self._view(row)

    async def probe(
        self, administration: AdministrationPort, principal: Principal
    ) -> AssistantApiProbe:
        async with self.sessions.begin() as db:
            await administration.require_super_admin(db, principal)
            row = await db.get(AssistantApiRow, 1)
            config = self._view(row)
            if not (config.base_url and config.model):
                return AssistantApiProbe(status="unconfigured", elapsed_ms=0)
            credential = self._credential(row)
        return await probe_model(
            self._endpoint(config),
            config.model,
            credential,
            config.temperature,
            config.timeout_seconds,
            self.trusted_endpoint,
            protocol=config.protocol,
        )

    async def runtime_model(self) -> ResponsesLearningHint | None:
        async with self.sessions() as db:
            row = await db.get(AssistantApiRow, 1)
            agent_settings = await load_agent_settings(db)
            if row.enabled is not None:
                if not (row.enabled and row.base_url and row.model):
                    return None
                config = self._view(row)
                try:
                    credential = self._credential(row)
                except SecretCipherUnavailable:
                    # An unreadable override fails closed without sending data to another provider.
                    return None
                if credential is None:
                    return None
                return self._model(
                    config.base_url,
                    config.model,
                    credential,
                    agent_settings=agent_settings,
                    protocol=config.protocol,
                    temperature=config.temperature,
                    max_tokens=config.max_tokens,
                    timeout_seconds=config.timeout_seconds,
                    custom_endpoint=config.api_type == "custom",
                    guarded_endpoint=True,
                    trusted_endpoint=self.trusted_endpoint,
                )
        if self.settings.learning_model_base_url and self.settings.learning_model_name:
            return self._model(
                self.settings.learning_model_base_url,
                self.settings.learning_model_name,
                self.settings.learning_model_api_key,
                agent_settings=agent_settings,
                reasoning_effort=self.settings.learning_model_reasoning_effort,
                chat_reasoning_effort=self.settings.learning_chat_reasoning_effort,
            )
        return None

    def _model(self, base_url: str, model: str, credential: SecretStr | None, **options):
        return ResponsesLearningHint(
            base_url,
            model,
            credential,
            review_mcp=self.settings.learning_review_mcp_enabled,
            context_bytes=self.settings.learning_model_context_bytes,
            record_usage=self.settings.learning_model_record_usage,
            **options,
        )
