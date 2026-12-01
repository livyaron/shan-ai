"""Why a password failed — properties only (2026-12-01: "wrong password on Android, right on iPhone")."""
from app.routers.login import failure_hints

def _verify(plain: str, stored: str) -> bool:     # stand-in for bcrypt: the "hash" is the password itself
    return plain == stored


def test_hints_name_the_likely_cause_and_never_carry_the_password():
    assert failure_hints("shan1234 ", "shan1234", _verify)["strip_ok"] is True
    he = failure_hints("דישמ1234", "shan1234", _verify)            # typed on the Hebrew layout
    assert he["hebrew_chars"] and he["hebrew_layout_ok"]
    assert failure_hints("Shan1234", "shan1234", _verify)["case_flipped_ok"] is True
    plain = failure_hints("other", "shan1234", _verify)
    assert not any(plain.values())
    assert set(plain) == {"edge_space", "strip_ok", "hebrew_chars", "hebrew_layout_ok", "case_flipped_ok"}
    assert all(isinstance(v, bool) for v in plain.values())   # nothing from the password itself reaches the log
