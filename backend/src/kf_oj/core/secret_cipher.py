"""Fernet storage for secrets that must be read back."""

from cryptography.fernet import Fernet, InvalidToken
from pydantic import SecretStr


class SecretCipherUnavailable(Exception):
    pass


class SecretCipher:
    def __init__(self, key: SecretStr | None) -> None:
        self.key = key

    def _fernet(self) -> Fernet:
        if self.key is not None:
            try:
                return Fernet(self.key.get_secret_value().encode())
            except ValueError:
                pass
        raise SecretCipherUnavailable

    def encrypt(self, value: SecretStr) -> bytes:
        return self._fernet().encrypt(value.get_secret_value().encode())

    def decrypt(self, ciphertext: bytes) -> str:
        try:
            return self._fernet().decrypt(ciphertext).decode()
        except InvalidToken:
            raise SecretCipherUnavailable from None
