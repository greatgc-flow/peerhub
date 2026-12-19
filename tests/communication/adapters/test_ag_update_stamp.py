"""#1201: every agy launch environment first marks agy's update check as just done (agy ignores its own switch on `-p`)."""
import os
import time
from pathlib import Path

import pytest

from peerhub.extensions.adapters import SPECS, launch_environment
from peerhub.extensions.adapters.ag_self_update import CHECK_STAMP, hold_update_check
from peerhub.extensions.quota_probes import common as probe_common

HOME_VAR = "USERPROFILE" if os.name == "nt" else "HOME"
OLD = time.time() - 3600


def _profile(tmp_path: Path, *, stamp: bool = True) -> tuple[dict[str, str], Path]:
    path = tmp_path / CHECK_STAMP
    path.parent.mkdir(parents=True)
    if stamp:
        path.touch()
        os.utime(path, (OLD, OLD))
    return {HOME_VAR: str(tmp_path)}, path


def test_launch_environment_refreshes_an_old_stamp(tmp_path):
    env, stamp = _profile(tmp_path)
    launch_environment(SPECS["ag"], env)
    assert stamp.stat().st_mtime > OLD + 3000


def test_launch_environment_creates_a_missing_stamp_in_an_existing_agy_folder(tmp_path):
    env, stamp = _profile(tmp_path, stamp=False)
    launch_environment(SPECS["ag"], env)
    assert stamp.is_file() and stamp.stat().st_size == 0


def test_quota_probe_environment_refreshes_the_stamp(tmp_path):
    env, stamp = _profile(tmp_path)
    probe_common.launch_env("ag", env)
    assert stamp.stat().st_mtime > OLD + 3000


def test_no_agy_folder_means_nothing_is_created(tmp_path):
    assert hold_update_check({HOME_VAR: str(tmp_path)}) is False
    assert not (tmp_path / ".gemini").exists()


def test_other_providers_leave_the_stamp_alone(tmp_path):
    env, stamp = _profile(tmp_path)
    for kind in ("cc", "cx"):
        launch_environment(SPECS[kind], env)
    assert stamp.stat().st_mtime == pytest.approx(OLD, abs=2)


def test_an_unusable_home_is_ignored():
    assert hold_update_check({}) is False
    assert hold_update_check({HOME_VAR: "relative/home"}) is False


def test_a_stamp_that_cannot_be_touched_never_breaks_the_launch(tmp_path, monkeypatch):
    env, _ = _profile(tmp_path)

    def refuse(self, *args, **kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "touch", refuse)
    assert hold_update_check(env) is False
    assert launch_environment(SPECS["ag"], env)["AGY_CLI_DISABLE_AUTO_UPDATE"] == "1"


def test_the_home_name_is_read_the_way_the_platform_reads_names(tmp_path):
    env, stamp = _profile(tmp_path)
    wrong_case = {HOME_VAR.lower() if os.name != "nt" else "UserProfile": env[HOME_VAR]}
    assert hold_update_check(wrong_case) is (os.name == "nt")  # Windows names are case-blind, POSIX names are not
    assert (stamp.stat().st_mtime > OLD + 3000) is (os.name == "nt")


def test_a_directory_named_like_the_stamp_is_left_alone(tmp_path):
    env, stamp = _profile(tmp_path, stamp=False)
    stamp.mkdir()
    os.utime(stamp, (OLD, OLD))
    assert hold_update_check(env) is False
    assert stamp.stat().st_mtime == pytest.approx(OLD, abs=2)
