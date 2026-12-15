"""Session-scoped fleet paths."""

from pathlib import Path

from cwcrew import config


def test_scoped_fleet(tmp_path: Path) -> None:
    def location(thread: str, parent: str) -> Path:
        root = tmp_path / parent / "repo"
        root.mkdir(parents=True, exist_ok=True)
        return config.fleet_dir(config.load({"CODEX_THREAD_ID": thread}, None, None), root, tmp_path)

    assert location("a", "one") != location("b", "one")
    assert location("a", "one") != location("a", "two")
