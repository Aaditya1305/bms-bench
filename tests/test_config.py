import json

from logmon.config import Config, load_config


def test_i2c_register_reads_default_to_one_second():
    assert Config().i2c_interval_s == 1.0


def test_old_i2c_default_is_migrated(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"config_version": 1, "i2c_interval_s": 2.0}), encoding="utf-8")

    cfg = load_config(path)
    assert cfg.config_version == 2
    assert cfg.i2c_interval_s == 1.0


def test_custom_i2c_interval_is_preserved(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"i2c_interval_s": 3.5}), encoding="utf-8")

    assert load_config(path).i2c_interval_s == 3.5
