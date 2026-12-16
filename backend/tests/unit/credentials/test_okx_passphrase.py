"""OKX passphrase 凭证链测试（schema/加密/解密，不发网络请求）。"""

import sqlite3

from credentials.service import CredentialsService
from credentials.store import CredentialsStore


def test_okx_passphrase_roundtrip(tmp_path):
    svc = CredentialsService(db_path=str(tmp_path / "credentials.db"))
    svc.add_account("okx-demo", "okx", "key-1", "secret-1", passphrase="pass-1")

    # 两元组接口保持向后兼容，bundle 才带 passphrase
    assert svc.get_credential("okx-demo") == ("key-1", "secret-1")
    assert svc.get_credential_bundle("okx-demo") == ("key-1", "secret-1", "pass-1")


def test_binance_account_has_no_passphrase(tmp_path):
    svc = CredentialsService(db_path=str(tmp_path / "credentials.db"))
    svc.add_account("binance-main", "binance", "key", "secret")
    assert svc.get_credential_bundle("binance-main") == ("key", "secret", None)


def test_legacy_db_is_altered_with_passphrase_column(tmp_path):
    db_path = str(tmp_path / "legacy.db")
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE credentials (
                id TEXT PRIMARY KEY,
                api_key_enc BLOB NOT NULL,
                api_secret_enc BLOB NOT NULL,
                fingerprint_hash TEXT NOT NULL,
                created_at TEXT NOT NULL,
                rotated_at TEXT
            );
            """
        )
    CredentialsStore(db_path)
    with sqlite3.connect(db_path) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(credentials)")}
    assert "passphrase_enc" in columns
