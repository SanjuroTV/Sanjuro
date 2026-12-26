import pytest
from sqlalchemy import delete

from sanjuro import public_ids
from sanjuro.db import write_transaction
from sanjuro.models import Setting

from .library_helpers import add_video


def test_round_trip_and_length_grows_with_the_id(app):
    with app.app_context():
        for number, length in ((1, 4), (16383, 4), (16384, 5), (2**20 - 1, 5), (2**20, 6), (2**56 - 1, 11)):
            text = public_ids.encode("video", number)
            assert len(text) == length, number
            assert public_ids.decode("video", text) == number
        with pytest.raises(ValueError):
            public_ids.encode("video", 2**56)
        for bad in (0, -1, True, "1", None):
            with pytest.raises(TypeError):
                public_ids.encode("video", bad)


def test_ids_are_distinct_unordered_and_per_kind(app):
    with app.app_context():
        texts = [public_ids.encode("video", n) for n in range(1, 4001)]
        assert len(set(texts)) == len(texts)
        assert texts != sorted(texts)
        assert all(public_ids.encode("series", n) != public_ids.encode("video", n) for n in range(1, 200))
        assert all(public_ids.decode("series", text) != n for n, text in enumerate(texts[:200], start=1))


def test_decode_rejects_what_isnt_an_id(app):
    with app.app_context():
        for bad in ("", "abc", "a" * 12, "ab.d", "ab d", None, 1234):
            assert public_ids.decode("video", bad) is None
        # Only 1 in 1024 strings of a length is valid, and a length holds only its own ids.
        valid = [public_ids.decode("video", public_ids.ALPHABET[i % 64] * 2 + public_ids.ALPHABET[i // 64] * 3) for i in range(4096)]
        found = [number for number in valid if number is not None]
        assert len(found) < 30 and all(number >= 2**14 for number in found)


def test_each_database_keeps_its_own_key(make_app):
    first, second = make_app(), make_app()
    with first.app_context():
        one = public_ids.encode("video", 7)
        assert public_ids.encode("video", 7) == one
    with second.app_context():
        assert public_ids.encode("video", 7) != one


def test_a_missing_key_is_an_error_not_a_write(app):
    with app.app_context():
        with write_transaction() as db:
            db.execute(delete(Setting).where(Setting.key == public_ids.KEY_SETTING))
        app.extensions.pop("sanjuro.public_id_hasher", None)
        with pytest.raises(RuntimeError, match="flask db upgrade"):
            public_ids.encode("video", 1)


def test_urls_take_public_ids_only(app):
    from .conftest import grant_to_role, new_client, signup

    with app.app_context(), write_transaction() as db:
        video_id = add_video(db, "a.mp4", "Alien").id
    signup(app.test_client(), "alice")
    grant_to_role(app, "user", "video.view")
    client = new_client(app, "alice")
    with app.app_context():
        public = public_ids.encode("video", video_id)
        assert app.url_map.bind("localhost").build("browse.watch", {"video_id": video_id}) == f"/watch/{public}"
    assert client.get(f"/watch/{public}").status_code == 200
    assert client.get(f"/watch/{video_id}").status_code == 404
    with app.app_context():
        assert client.get(f"/watch/{public_ids.encode('series', video_id)}").status_code == 404
