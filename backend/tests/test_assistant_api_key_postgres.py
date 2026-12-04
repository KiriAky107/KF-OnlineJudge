import asyncio
import secrets

import httpx
from conftest import connect
from cryptography.fernet import Fernet

from kf_oj.api.app import create_app
from kf_oj.core.settings import Settings


def test_assistant_api_key_is_encrypted_and_never_returned(postgres_url):
    async def exercise():
        key = "fixture-" + secrets.token_hex(24)
        encryption_key = Fernet.generate_key()
        origin = "http://127.0.0.1:8000"
        path = "/api/v1/admin/settings/assistant-api"
        settings = Settings(
            _env_file=None,
            environment="test",
            browser_origins=(origin,),
            database_url=postgres_url,
            learning_model_encryption_key=encryption_key.decode(),
        )
        app = create_app(settings)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app), base_url=origin, headers={"origin": origin}
            ) as client,
        ):
            password = secrets.token_urlsafe(24)
            await app.state.identity.create_account("assistant_admin", password)
            db = await connect(postgres_url)
            try:
                await db.execute("UPDATE accounts SET role = 'super_admin'")
                login = await client.post(
                    "/api/v1/auth/login",
                    json={"username": "assistant_admin", "password": password},
                )
                assert login.status_code == 200
                saved = await client.put(
                    path,
                    headers={"x-csrf-token": client.cookies["kf_csrf"]},
                    json={
                        "enabled": True,
                        "base_url": "https://models.example.test/v1",
                        "model": "fixture-model",
                        "api_key": key,
                    },
                )
                read = await client.get(path)
                for response in (saved, read):
                    assert response.status_code == 200
                    assert response.json()["has_api_key"] is True
                    assert response.json()["api_key_hint"] == "••••••••"
                    assert "api_key" not in response.json()
                    assert key not in response.text
                ciphertext = await db.fetchval(
                    "SELECT api_key_ciphertext FROM learning_assistant_api_settings WHERE id = 1"
                )
                assert key.encode() not in ciphertext
                assert Fernet(encryption_key).decrypt(ciphertext) == key.encode()
            finally:
                await db.close()

    asyncio.run(exercise())
