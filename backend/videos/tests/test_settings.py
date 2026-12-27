# Guards the test setup itself. The suite can be run inside the live web
# container, where the real folders are mounted, and approving a boundary in a
# test really does run an encode that creates folders.
import os
import tempfile

from django.conf import settings

# Only ever read from (VIDEO_ROOT is also mounted read-only), or written by
# collectstatic alone.
NOT_WRITTEN_BY_THE_APP = {"VIDEO_ROOT", "STATIC_ROOT"}


def test_no_folder_the_app_writes_to_is_a_real_one():
    # Goes by name rather than listing today's settings, so a newly added
    # folder fails here until settings_test.py points it somewhere harmless.
    folders = {
        name: str(getattr(settings, name))
        for name in dir(settings)
        if name.endswith(("_DIR", "_ROOT")) and name not in NOT_WRITTEN_BY_THE_APP and getattr(settings, name)
    }
    folders.pop("BASE_DIR", None)
    assert {"OUTPUT_ROOT", "TEMP_SCENE_CLIPS_DIR", "PREVIEW_CLIPS_DIR"} <= folders.keys()

    temp = os.path.realpath(tempfile.gettempdir())
    real = {name: path for name, path in folders.items() if not os.path.realpath(path).startswith(temp + os.sep)}
    assert real == {}
