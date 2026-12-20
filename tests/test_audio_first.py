"""Setting audio_first (2026-12-20, the owner): between releases of the same video quality the best audio wins;
surround beats 2.0 / mono (even lossless FLAC 2.0), then the codec, then channels; unknown audio comes last."""
import pytest

from app import db, decision
from app.parser import audio_info, audio_rank
from app.services.newznab import Release


@pytest.mark.parametrize("title,codec,ch", [
    ("Rivers.Edge.1986.1080p.BluRay.FLAC.2.0.x264-ASD87", "FLAC", 2.0),
    ("River's.Edge.1986.720p.BluRay.FLAC1.0.x264-VietHD", "FLAC", 1.0),
    ("Rivers.Edge.2018.1080p.BluRay.DTS-HD.MA.5.1.x264-PbK", "DTS-HD MA", 5.1),
    ("Rivers.Edge.1986.1080p.AMZN.WEB-DL.DDP2.0.H.264-pawel2006", "DD+", 2.0),
    ("Heat.1995.2160p.UHD.BluRay.TrueHD.7.1.Atmos.HEVC-W4NK3R", "TrueHD Atmos", 7.1),
    ("Heat.1995.1080p.BluRay.DTS-X.7.1.x264-GRP", "DTS-X", 7.1),
    ("Heat.1995.2160p.AMZN.WEB-DL.DDP5.1.Atmos.H.265-GRP", "Atmos", 5.1),
    ("Heat.1995.1080p.BluRay.Atmos.x264-GRP", "Atmos", None),
    ("Heat.1995.1080p.BluRay.DTS.x264-GRP", "DTS", None),
    ("Heat.1995.1080p.BluRay.DTS-ES.6.1.x264-GRP", "DTS-ES", 6.1),
    ("Heat.1995.1080p.BluRay.DTS-HD.HRA.7.1.x264-GRP", "DTS-HD HRA", 7.1),
    ("Heat.1995.1080p.BluRay.AC3.5.1.x264-GRP", "DD", 5.1),
    ("Heat.1995.1080p.BluRay.DD5.1.x264-GRP", "DD", 5.1),
    ("Heat.1995.1080p.WEB-DL.AAC2.0.H.264-GRP", "AAC", 2.0),
    ("Heat.1995.1080p.BluRay.LPCM.2.0.x264-GRP", "PCM", 2.0),
    ("Heat.1995.1080p.BluRay.x264-SiNNERS", None, None),
    ("Heat.1995.1080p.BluRay.Mono.x264-GRP", None, 1.0),
])
def test_reads_audio_from_names(title, codec, ch):
    assert audio_info(title) == (codec, ch)


def test_surround_first_then_codec_then_channels():
    order = [
        "M.1995.1080p.BluRay.TrueHD.7.1.Atmos.x264-A",
        "M.1995.1080p.WEB-DL.DDP5.1.Atmos.H.264-A",   # any Dolby Atmos is above DTS:X and DTS-HD MA (the owner)
        "M.1995.1080p.BluRay.DTS-X.7.1.x264-A",
        "M.1995.1080p.BluRay.DTS-HD.MA.7.1.x264-A",
        "M.1995.1080p.BluRay.DTS-HD.MA.5.1.x264-A",
        "M.1995.1080p.BluRay.DTS.5.1.x264-A",
        "M.1995.1080p.BluRay.DTS.x264-A",           # DTS with no channels given: taken as surround
        "M.1995.1080p.BluRay.AC3.5.1.x264-A",
        "M.1995.1080p.BluRay.FLAC.2.0.x264-A",      # lossless stereo loses to any surround (the owner's choice)
        "M.1995.1080p.BluRay.DDP2.0.x264-A",
        "M.1995.1080p.BluRay.AAC.2.0.x264-A",
        "M.1995.1080p.BluRay.x264-A",               # says nothing about audio: last
    ]
    ranks = [audio_rank(t) for t in order]
    assert ranks == sorted(ranks, reverse=True) and len(set(ranks)) == len(ranks)


def _rel(title):
    return Release(title=title, guid=title, link="http://x/" + title, size=10 * 1024 ** 3, indexer="i", indexer_id=1)


def test_movie_search_takes_best_audio_only_within_the_same_video_quality(env):
    db.ex("INSERT INTO movies (tmdb_id, title, year, tier, profile) VALUES (1, 'Heat', 1995, 'hd', 'hd-bluray-web')")
    movie = db.one("SELECT * FROM movies")
    rels = [_rel("Heat.1995.1080p.BluRay.FLAC.2.0.x264-AAA"), _rel("Heat.1995.1080p.BluRay.DTS.5.1.x264-BBB"),
            _rel("Heat.1995.720p.BluRay.DTS-HD.MA.7.1.x264-CCC"), _rel("Heat.1995.1080p.WEB-DL.DDP5.1.H.264-DDD")]
    off = [d.release.title for d in decision.decide_movie(movie, rels) if d.accepted]
    db.save_settings({"audio_first": True})
    on = [d.release.title for d in decision.decide_movie(movie, rels) if d.accepted]
    assert on[0] == "Heat.1995.1080p.BluRay.DTS.5.1.x264-BBB"       # 1080p Bluray, surround beats FLAC 2.0
    assert on.index("Heat.1995.1080p.BluRay.FLAC.2.0.x264-AAA") < on.index("Heat.1995.720p.BluRay.DTS-HD.MA.7.1.x264-CCC")
    assert sorted(off) == sorted(on)  # nothing newly accepted or refused, only the order
