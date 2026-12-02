from app.core.digest import digest_args


def test_digest_ignores_key_order() -> None:
    assert digest_args({"a": 1, "b": {"c": 2, "d": 3}}) == digest_args(
        {"b": {"d": 3, "c": 2}, "a": 1}
    )


def test_digest_changes_when_a_value_changes() -> None:
    assert digest_args({"amount": 42}) != digest_args({"amount": 43})


def test_digest_is_sha256_hex() -> None:
    digest = digest_args({"tool": "email.send"})
    assert len(digest) == 64
    assert set(digest) <= set("0123456789abcdef")
