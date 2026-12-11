from app.services.storage_analytics import is_safe_quarantine_path


def test_quarantine_path_guard_blocks_normal_files() -> None:
    assert is_safe_quarantine_path("D:/Projects/.solid_quarantine/2026-12-11/abc_copy.pdf")
    assert is_safe_quarantine_path("/data/.solid_quarantine/2026-12-11/old.png")
    assert not is_safe_quarantine_path("D:/Projects/Alpha/important.pdf")
    assert not is_safe_quarantine_path("/home/user/Documents/passport.pdf")
