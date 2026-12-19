from pathlib import Path

from agvs_core.timeline_builder import resolve_cut_media_path


def test_rover_snapshot_prefers_lightroom_curated_export(tmp_path: Path):
    raw = tmp_path / "raw"
    (raw / "lr_curated").mkdir(parents=True)
    (raw / "IMG_1797632302966.JPG").write_bytes(b"raw")
    (raw / "lr_curated" / "IMG_1797632302966.jpg").write_bytes(b"leveled")
    proj, ov = tmp_path / "proj", tmp_path / "ov"
    proj.mkdir(); ov.mkdir()
    got = resolve_cut_media_path("IMG_1797632302966.JPG", proj_dir=proj, overlays_dir=ov, raw_dir=raw)
    assert got == raw / "lr_curated" / "IMG_1797632302966.jpg"
