# Video.path is opened by the stream view and passed to ffmpeg, so it must
# never point outside VIDEO_ROOT -- however it got there.
import pytest
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from videos.models import Video

pytestmark = pytest.mark.django_db


@pytest.fixture
def library(tmp_path, settings):
    root = tmp_path / "videos"
    root.mkdir()
    (root / "tape.mp4").write_bytes(b"video bytes")
    (tmp_path / "secret.txt").write_bytes(b"secret")
    # Shares the root's name as a prefix: a plain startswith() would pass it.
    (tmp_path / "videos_other").mkdir()
    (tmp_path / "videos_other" / "tape.mp4").write_bytes(b"secret")
    (root / "link.mp4").symlink_to(tmp_path / "secret.txt")
    settings.VIDEO_ROOT = str(root)
    return root


@pytest.fixture
def client():
    client = APIClient()
    client.force_authenticate(user=get_user_model().objects.create_user(username="u"))
    return client


OUTSIDE = ["/etc/passwd", "{root}/../secret.txt", "{root}/../videos_other/tape.mp4", "{root}/link.mp4", "{root}", "tape.mp4"]


@pytest.mark.parametrize("path", OUTSIDE)
def test_cannot_add_a_path_outside_the_library(client, library, path):
    response = client.post("/api/videos/", {"path": path.format(root=library)}, format="json")
    assert response.status_code == 400
    assert "path" in response.json()
    assert not Video.objects.exists()


@pytest.mark.parametrize("path", OUTSIDE)
def test_cannot_repoint_an_existing_video_outside_the_library(client, library, path):
    video = Video.objects.create(path=str(library / "tape.mp4"))
    response = client.patch(f"/api/videos/{video.id}/", {"path": path.format(root=library)}, format="json")
    assert response.status_code == 400
    video.refresh_from_db()
    assert video.path == str(library / "tape.mp4")


def test_stream_refuses_a_row_that_already_points_outside(client, library):
    video = Video.objects.create(path=str(library.parent / "secret.txt"))
    assert client.get(f"/api/videos/{video.id}/stream/").status_code == 404


def test_library_video_can_be_edited_and_streamed(client, library):
    video = Video.objects.create(path=str(library / "tape.mp4"))
    response = client.get(f"/api/videos/{video.id}/stream/")
    assert response.status_code == 200
    assert b"".join(response.streaming_content) == b"video bytes"
    # A PATCH that doesn't touch path must not trip the check.
    assert client.patch(f"/api/videos/{video.id}/", {"marked_done": False}, format="json").status_code == 200
