# Copyright (C) 2026 Adam Jenkins
# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline tests: a tiny region fixture and a fake BMKG response, no network needed."""
import json
import os
import sys
from datetime import datetime

import pytest
import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import cuaca as b  # noqa: E402

_REAL_LOAD_ALERTS = b.load_alerts


@pytest.fixture(autouse=True)
def isolated_cache(tmp_path, monkeypatch):
    """Never touch the real ~/.cache during tests."""
    monkeypatch.setenv("BMKG_CACHE_DIR", str(tmp_path / "cache"))


@pytest.fixture(autouse=True)
def no_live_alerts(monkeypatch):
    """Tests whose fake network answers every URL with a forecast must not hit the warning
    feed. Warning tests opt back in with the `live_alerts` fixture."""
    def disabled(*a, **k):
        raise b.BmkgNetworkError("warning feed disabled in tests")
    monkeypatch.setattr(b, "load_alerts", disabled)


@pytest.fixture
def live_alerts(monkeypatch):
    monkeypatch.setattr(b, "load_alerts", _REAL_LOAD_ALERTS)


FIXTURE_CSV = """51,BALI
51.04,KAB. GIANYAR
51.04.03,Gianyar
51.04.03.1006,Gianyar
51.04.05,Ubud
51.04.05.1005,Ubud
51.04.05.1006,Lodtunduh
51.71,KOTA DENPASAR
51.71.01,Denpasar Selatan
51.71.01.1003,Sanur
51.03,KAB. BADUNG
51.03.01,Kuta
51.03.01.1001,Sanur Kaja
12,SUMATERA UTARA
12.07,KAB. DELI SERDANG
12.07.28,Lubuk Pakam
12.07.28.1007,"Lubuk Pakam I,II"
12.07.28.1008,Pasi Kuala Ba'u
"""


@pytest.fixture(scope="module")
def db(tmp_path_factory):
    path = tmp_path_factory.mktemp("data") / "wilayah.csv"
    path.write_text(FIXTURE_CSV, encoding="utf-8")
    return b.load_wilayah(str(path))


def names(db, query):
    return [path["village"] for _, path in b.search_location(query, *db)]


# ---------------------------------------------------------------- search
def test_plain_search(db):
    assert names(db, "ubud") == ["Ubud", "Lodtunduh"]  # village first, then rest of the district


def test_comma_in_query_is_ignored(db):
    # This was the README's headline example and used to return nothing.
    assert names(db, "ubud, gianyar")[0] == "Ubud"
    assert names(db, "ubud,gianyar") == names(db, "ubud gianyar")


def test_kabupaten_matches_kab_prefix(db):
    assert "Gianyar" in names(db, "Kabupaten Gianyar")
    assert names(db, "kota denpasar") == ["Sanur"]


def test_village_name_match_ranks_first(db):
    # Lodtunduh is in Gianyar too, but "Ubud" the village must win.
    assert names(db, "ubud gianyar")[0] == "Ubud"


def test_exact_name_ranks_before_partial(db):
    assert names(db, "sanur") == ["Sanur", "Sanur Kaja"]


def test_apostrophes_and_punctuation_in_names(db):
    assert names(db, "bau") == ["Pasi Kuala Ba'u"]
    assert names(db, "ba'u") == ["Pasi Kuala Ba'u"]
    assert names(db, "lubuk pakam i ii") == ["Lubuk Pakam I,II"]


def test_empty_and_unmatched(db):
    assert names(db, "") == []
    assert names(db, "  ,, ") == []
    assert names(db, "zzzz") == []


def test_accents_and_case_ignored(db):
    assert names(db, "ÜBUD")[0] == "Ubud"


# ---------------------------------------------------------------- time handling
def slot(local, utc, **kw):
    d = {"local_datetime": local, "utc_datetime": utc, "weather_desc": "Cerah",
         "t": 29, "hu": 70, "ws": 5, "wd": "E", "wd_deg": 90, "tcc": 40, "vs_text": "< 10 km"}
    d.update(kw)
    return d


# WITA = UTC+8
SLOTS = [
    slot("2026-08-20 09:00:00", "2026-08-20 01:00:00"),
    slot("2026-08-20 12:00:00", "2026-08-20 04:00:00"),
    slot("2026-08-20 15:00:00", "2026-08-20 07:00:00"),
    slot("2026-08-21 06:00:00", "2026-08-20 22:00:00"),
    slot("2026-08-21 09:00:00", "2026-08-21 01:00:00"),
]


def test_region_now_uses_region_offset_not_machine_clock():
    now_utc = datetime(2026, 8, 20, 5, 30)  # 13:30 in WITA
    assert b.region_now(SLOTS, now_utc=now_utc) == datetime(2026, 8, 20, 13, 30)


def test_region_now_across_midnight():
    now_utc = datetime(2026, 8, 20, 17, 0)  # already Aug 21, 01:00 in WITA
    assert b.region_now(SLOTS, now_utc=now_utc).date() == datetime(2026, 8, 21).date()


def test_pick_next_skips_past_slots():
    block, stale = b.pick_next_forecast(SLOTS, datetime(2026, 8, 20, 13, 30))
    assert block["local_datetime"] == "2026-08-20 15:00:00" and not stale


def test_pick_next_flags_stale_data():
    block, stale = b.pick_next_forecast(SLOTS, datetime(2026, 9, 1, 0, 0))
    assert stale and block["local_datetime"] == "2026-08-21 09:00:00"


def test_region_now_falls_back_without_utc_field():
    slots = [slot("2026-08-20 09:00:00", None)]
    assert isinstance(b.region_now(slots), datetime)


# ---------------------------------------------------------------- BMKG fetch / errors
class FakeResp:
    def __init__(self, payload=None, status=200, text_ok=True):
        self._payload, self.status_code, self._ok = payload, status, text_ok

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(f"{self.status_code} error", response=self)

    def json(self):
        if not self._ok:
            raise ValueError("not json")
        return self._payload


def payload(slots):
    return {"lokasi": {"desa": "Ubud", "kecamatan": "Ubud", "kotkab": "KAB. GIANYAR", "provinsi": "BALI"},
            "data": [{"cuaca": [slots]}]}


def test_invalid_code_rejected_before_any_request(monkeypatch):
    monkeypatch.setattr(b.requests, "get", lambda *a, **k: pytest.fail("should not call BMKG"))
    with pytest.raises(b.BmkgError, match="not a valid region code"):
        b.get_forecast_data("nonsense")


def test_http_404_gives_friendly_error(monkeypatch):
    monkeypatch.setattr(b.requests, "get", lambda *a, **k: FakeResp(status=404))
    with pytest.raises(b.BmkgError, match="no forecast for region code"):
        b.get_forecast_data("99.99.99.9999")


def test_network_failure(monkeypatch):
    def boom(*a, **k):
        raise requests.exceptions.ConnectionError("down")
    monkeypatch.setattr(b.requests, "get", boom)
    with pytest.raises(b.BmkgError, match="Failed to fetch"):
        b.get_forecast_data("51.04.05.1005")


def test_non_json_and_empty_responses(monkeypatch):
    monkeypatch.setattr(b.requests, "get", lambda *a, **k: FakeResp(text_ok=False))
    with pytest.raises(b.BmkgError, match="non-JSON"):
        b.get_forecast_data("51.04.05.1005")
    monkeypatch.setattr(b.requests, "get", lambda *a, **k: FakeResp({}))
    with pytest.raises(b.BmkgError, match="no data"):
        b.get_forecast_data("51.04.05.1005")


def test_json_error_goes_to_stdout_as_json(monkeypatch, capsys, db):
    monkeypatch.setattr(b, "load_wilayah", lambda *a, **k: db)
    monkeypatch.setattr(b.requests, "get", lambda *a, **k: FakeResp(status=404))
    rc = b.main(["--code", "99.99.99.9999", "--json"])
    out, err = capsys.readouterr()
    assert rc == 1 and err == ""
    assert "error" in json.loads(out)


def test_text_error_goes_to_stderr(monkeypatch, capsys, db):
    monkeypatch.setattr(b, "load_wilayah", lambda *a, **k: db)
    monkeypatch.setattr(b.requests, "get", lambda *a, **k: FakeResp(status=404))
    rc = b.main(["--code", "99.99.99.9999"])
    out, err = capsys.readouterr()
    assert rc == 1 and out == "" and "no forecast" in err


def test_json_output_shape(monkeypatch):
    monkeypatch.setattr(b.requests, "get", lambda *a, **k: FakeResp(payload(SLOTS)))
    monkeypatch.setattr(b, "region_now", lambda flat: datetime(2026, 8, 20, 13, 30))
    r = b.build_forecast_json("51.04.05.1005")
    assert r["next_forecast"]["datetime"] == "2026-08-20 15:00:00"
    assert r["tomorrow_morning_forecast"]["datetime"] == "2026-08-21 09:00:00"
    assert "warning" not in r and r["location"]["label"] == "Ubud, Ubud, KAB. GIANYAR, BALI"


# ---------------------------------------------------------------- --code --save
@pytest.fixture
def cfg_path(tmp_path, monkeypatch):
    p = tmp_path / "config.json"
    monkeypatch.setattr(b, "CONFIG_PATH", str(p))
    return p


def test_save_with_code_stores_a_real_label(monkeypatch, cfg_path, db):
    monkeypatch.setattr(b.requests, "get", lambda *a, **k: FakeResp(payload(SLOTS)))
    monkeypatch.setattr(b, "load_wilayah", lambda *a, **k: db)
    assert b.main(["--code", "51.04.05.1005", "--save"]) == 0
    saved = json.loads(cfg_path.read_text())["default_location"]
    assert saved == {"code": "51.04.05.1005", "label": "Ubud, Ubud, KAB. GIANYAR, BALI"}


def test_bad_code_is_never_saved(monkeypatch, cfg_path, db):
    monkeypatch.setattr(b.requests, "get", lambda *a, **k: FakeResp(status=404))
    monkeypatch.setattr(b, "load_wilayah", lambda *a, **k: db)
    assert b.main(["--code", "51.04.05.9999", "--save"]) == 1
    assert b.main(["--code", "typo", "--save"]) == 1
    assert not cfg_path.exists()


def test_code_unknown_to_csv_falls_back_to_bmkg_label(monkeypatch, cfg_path, db):
    monkeypatch.setattr(b.requests, "get", lambda *a, **k: FakeResp(payload(SLOTS)))
    monkeypatch.setattr(b, "load_wilayah", lambda *a, **k: db)
    assert b.main(["--code", "51.04.05.7777", "--save"]) == 0
    assert json.loads(cfg_path.read_text())["default_location"]["label"].startswith("Ubud")


def test_no_default_location_json(monkeypatch, cfg_path, capsys):
    assert b.main(["--json"]) == 1
    assert "error" in json.loads(capsys.readouterr().out)


def test_download_progress_goes_to_stderr(monkeypatch, tmp_path, capsys):
    """Progress chatter on stdout would corrupt --json output on a first run."""
    class R:
        content = FIXTURE_CSV.encode()
        def raise_for_status(self): pass
    monkeypatch.setattr(b, "WILAYAH_CSV", str(tmp_path / "wilayah.csv"))
    monkeypatch.setattr(b.requests, "get", lambda *a, **k: R())
    b.ensure_wilayah_csv()
    out, err = capsys.readouterr()
    assert out == "" and "Downloading" in err


# ====================================================================== cache
CODE = "51.04.05.1005"


def counting_get(monkeypatch, response_factory=None):
    calls = []

    def fake(*a, **k):
        calls.append(1)
        return response_factory() if response_factory else FakeResp(payload(SLOTS))
    monkeypatch.setattr(b.requests, "get", fake)
    return calls


def test_second_call_within_ttl_uses_cache(monkeypatch):
    calls = counting_get(monkeypatch)
    first = b.load_forecast(CODE, now=1000.0)
    second = b.load_forecast(CODE, now=1000.0 + 600)
    assert len(calls) == 1
    assert first.cache_age is None and second.cache_age == 600
    assert second.slots == first.slots and second.label == first.label and not second.offline


def test_expired_cache_is_refetched(monkeypatch):
    calls = counting_get(monkeypatch)
    b.load_forecast(CODE, now=1000.0)
    fc = b.load_forecast(CODE, now=1000.0 + b.CACHE_TTL_SECONDS + 1)
    assert len(calls) == 2 and fc.cache_age is None


def test_refresh_bypasses_cache_but_updates_it(monkeypatch):
    calls = counting_get(monkeypatch)
    b.load_forecast(CODE, now=1000.0)
    b.load_forecast(CODE, refresh=True, now=1010.0)
    assert len(calls) == 2
    assert b.load_forecast(CODE, now=1020.0).cache_age == 10  # cache was rewritten


def test_network_failure_falls_back_to_expired_cache(monkeypatch):
    counting_get(monkeypatch)
    b.load_forecast(CODE, now=1000.0)

    def boom(*a, **k):
        raise requests.exceptions.ConnectionError("no wifi")
    monkeypatch.setattr(b.requests, "get", boom)
    fc = b.load_forecast(CODE, now=1000.0 + 7200)
    assert fc.offline and fc.cache_age == 7200 and fc.slots == SLOTS


def test_network_failure_without_cache_raises(monkeypatch):
    def boom(*a, **k):
        raise requests.exceptions.ConnectionError("no wifi")
    monkeypatch.setattr(b.requests, "get", boom)
    with pytest.raises(b.BmkgNetworkError):
        b.load_forecast(CODE)


def test_unknown_region_does_not_fall_back_to_cache(monkeypatch):
    """A 404 means 'no such region', not 'BMKG is down' - don't mask it with old data."""
    counting_get(monkeypatch)
    b.load_forecast(CODE, now=1000.0)
    monkeypatch.setattr(b.requests, "get", lambda *a, **k: FakeResp(status=404))
    with pytest.raises(b.BmkgError) as exc:
        b.load_forecast(CODE, refresh=True, now=2000.0)
    assert not isinstance(exc.value, b.BmkgNetworkError)


def test_cache_is_per_region(monkeypatch):
    calls = counting_get(monkeypatch)
    b.load_forecast("51.04.05.1005", now=1.0)
    b.load_forecast("51.04.03.1006", now=2.0)
    assert len(calls) == 2


def test_corrupt_cache_is_ignored(monkeypatch):
    calls = counting_get(monkeypatch)
    b.load_forecast(CODE, now=1000.0)
    path = b._cache_path(CODE)
    for junk in ("{not json", "[]", json.dumps({"version": 99}), json.dumps(
            {"version": b.CACHE_VERSION, "fetched_at": "x", "slots": []})):
        with open(path, "w") as f:
            f.write(junk)
        assert b.load_forecast(CODE, now=1001.0).cache_age is None
    assert len(calls) == 5


def test_unwritable_cache_dir_does_not_break_forecasts(monkeypatch, tmp_path):
    blocker = tmp_path / "a_file"
    blocker.write_text("x")
    monkeypatch.setenv("BMKG_CACHE_DIR", str(blocker / "sub"))  # can't mkdir under a file
    counting_get(monkeypatch)
    assert b.load_forecast(CODE).slots == SLOTS


def test_empty_forecast_is_not_cached(monkeypatch):
    counting_get(monkeypatch, lambda: FakeResp(payload([])))
    b.load_forecast(CODE, now=1.0)
    assert not os.path.exists(b._cache_path(CODE))


def test_cache_dir_resolution(monkeypatch):
    monkeypatch.delenv("BMKG_CACHE_DIR")
    monkeypatch.setenv("XDG_CACHE_HOME", "/xdg")
    assert b.cache_dir() == os.path.join("/xdg", "cuaca")
    monkeypatch.setenv("BMKG_CACHE_DIR", "/custom")
    assert b.cache_dir() == "/custom"


def test_human_duration():
    assert b.human_duration(5) == "5 s"
    assert b.human_duration(300) == "5 min"
    assert b.human_duration(5400) == "1h 30m"
    assert b.human_duration(7200) == "2h"
    assert b.human_duration(90000) == "1d 1h"
    assert b.human_duration(-5) == "0 s"


def test_json_reports_cache_age_and_offline_warning(monkeypatch):
    counting_get(monkeypatch)
    monkeypatch.setattr(b, "region_now", lambda flat: datetime(2026, 8, 20, 13, 30))
    fresh = b.build_forecast_json(CODE)
    assert "cache" not in fresh

    def boom(*a, **k):
        raise requests.exceptions.ConnectionError("down")
    monkeypatch.setattr(b.requests, "get", boom)
    # Age the cache entry by rewriting fetched_at.
    path = b._cache_path(CODE)
    entry = json.load(open(path))
    entry["fetched_at"] -= 7200
    json.dump(entry, open(path, "w"))
    old = b.build_forecast_json(CODE)
    assert old["cache"]["offline_fallback"] is True and old["cache"]["age_seconds"] >= 7200
    assert "could not be reached" in old["warning"]


def test_cache_footer_hidden_for_brand_new_copy():
    assert b.cache_notes(b.Forecast("x", [], 5.0, False)) == (None, None)
    assert "10 min" in b.cache_notes(b.Forecast("x", [], 600.0, False))[1]
    assert "Couldn't reach BMKG" in b.cache_notes(b.Forecast("x", [], 600.0, True))[0]


# ====================================================================== rain
def series(descs, start="2026-08-20 09:00:00"):
    """Consecutive 3-hourly WITA slots with the given weather descriptions."""
    from datetime import timedelta
    t0 = datetime.strptime(start, b.DATETIME_FMT)
    out = []
    for i, d in enumerate(descs):
        loc = t0 + timedelta(hours=3 * i)
        out.append(slot(loc.strftime(b.DATETIME_FMT),
                        (loc - timedelta(hours=8)).strftime(b.DATETIME_FMT), weather_desc=d))
    return out


NOW = datetime(2026, 8, 20, 10, 0)  # slot 09:00 is "current"; next slot is 12:00


def test_wet_detection():
    for d in ("Hujan Ringan", "Hujan Sedang", "Hujan Lebat", "Hujan Lokal", "Hujan Local",
              "Hujan Petir", "Hujan Petir Kencang", "Petir", "hujan ringan"):
        assert b.is_wet(d), d
    for d in ("Cerah", "Berawan", "Kabut", "Udara Kabur", None, ""):
        assert not b.is_wet(d), d


def test_severity_ordering():
    ranks = [b.rain_rank(d) for d in ("Hujan Ringan", "Hujan Lokal", "Hujan Sedang",
                                      "Hujan Lebat", "Hujan Petir", "Hujan Petir Kencang")]
    assert ranks == sorted(ranks) and len(set(ranks)) == 6


def test_dry_window():
    an = b.analyze_rain(series(["Cerah", "Berawan", "Cerah", "Cerah"]), NOW, 12)
    assert an["will_rain"] is False and an["episodes"] == [] and an["heaviest"] is None
    assert b.rain_headline(an, NOW) == "No rain forecast in the next 12 hours."


def test_rain_later_today():
    an = b.analyze_rain(series(["Cerah", "Berawan", "Hujan Sedang", "Hujan Ringan", "Cerah"]), NOW, 24)
    assert an["will_rain"] and not an["raining_now"]
    assert an["starts"] == "2026-08-20 15:00:00" and an["starts_in_minutes"] == 300
    assert an["ends"] == "2026-08-20 21:00:00" and an["ends_known"]
    assert an["heaviest"]["weather_desc_en"] == "Moderate Rain"
    assert an["rainy_forecasts"] == 2
    assert b.rain_headline(an, NOW) == "Rain expected from 15:00 (in about 5h), until about 21:00."


def test_raining_now():
    an = b.analyze_rain(series(["Hujan Sedang", "Hujan Ringan", "Cerah"]), NOW, 12)
    assert an["raining_now"] and an["starts_in_minutes"] == 0
    assert an["ends"] == "2026-08-20 15:00:00"
    assert b.rain_headline(an, NOW).startswith("Rain is forecast right now")
    assert b.rain_phrase(an, NOW) == "raining until ~15:00"


def test_old_slot_is_not_treated_as_current():
    # Last slot is >3h old, so it no longer describes "now".
    an = b.analyze_rain(series(["Hujan Lebat"]), datetime(2026, 8, 20, 13, 0), 12)
    assert not an["raining_now"] and an["will_rain"] is None


def test_rain_beyond_horizon_is_ignored():
    slots = series(["Cerah", "Cerah", "Cerah", "Hujan Lebat"])  # rain at 18:00
    assert b.analyze_rain(slots, NOW, 3)["will_rain"] is False
    assert b.analyze_rain(slots, NOW, 12)["will_rain"] is True


def test_multiple_episodes_and_followups():
    slots = series(["Cerah", "Hujan Ringan", "Cerah", "Cerah", "Hujan Petir", "Hujan Petir", "Cerah"])
    an = b.analyze_rain(slots, NOW, 24)
    assert [e["starts"] for e in an["episodes"]] == ["2026-08-20 12:00:00", "2026-08-20 21:00:00"]
    assert an["episodes"][1]["ends"] == "2026-08-21 03:00:00"
    assert an["heaviest"]["weather_desc_en"] == "Thunderstorm"
    assert an["heaviest"]["datetime"] == "2026-08-20 21:00:00"  # earliest of equally-heavy slots
    assert b.rain_followups(an, NOW) == ["Again from 21:00 until about 03:00 tomorrow."]


def test_rainy_spell_can_outlast_the_window():
    slots = series(["Cerah", "Hujan Ringan", "Hujan Ringan", "Hujan Ringan", "Cerah"])
    an = b.analyze_rain(slots, NOW, 3)  # window ends 13:00; only the 12:00 slot is inside
    assert an["total_forecasts"] == 2 and an["rainy_forecasts"] == 1
    assert an["ends"] == "2026-08-20 21:00:00"  # looks past the window to find the real end


def test_data_ending_while_still_raining():
    an = b.analyze_rain(series(["Cerah", "Hujan Sedang", "Hujan Sedang"]), NOW, 24)
    assert an["ends"] is None and an["ends_known"] is False
    assert "continuing to the end of BMKG's forecast" in b.rain_headline(an, NOW)
    assert b.rain_phrase(an, NOW).startswith("rain 12:00")


def test_all_slots_in_the_past():
    an = b.analyze_rain(series(["Cerah", "Hujan Sedang"]), datetime(2026, 9, 1, 0, 0), 24)
    assert an["will_rain"] is None and an["total_forecasts"] == 0
    assert "out of date" in b.rain_headline(an, NOW)
    assert b.rain_phrase(an, NOW) == "forecast out of date"


def test_empty_slot_list():
    an = b.analyze_rain([], NOW, 12)
    assert an["will_rain"] is None and an["forecast_ends"] is None


def test_unsorted_input_is_handled():
    slots = series(["Cerah", "Berawan", "Hujan Sedang"])
    an = b.analyze_rain(list(reversed(slots)), NOW, 24)
    assert an["starts"] == "2026-08-20 15:00:00"


def test_rain_tomorrow_wording():
    slots = series(["Cerah"] * 6 + ["Hujan Lebat"])  # 03:00 on the 21st
    an = b.analyze_rain(slots, datetime(2026, 8, 20, 22, 0), 12)
    assert an["will_rain"]
    assert "from 03:00 tomorrow" in b.rain_headline(an, datetime(2026, 8, 20, 22, 0))


# ---------------------------------------------------------------- CLI: --rain / --oneline
@pytest.fixture
def wired(monkeypatch, db):
    """CLI wired to a fake BMKG response; 'now' is fixed at 13:30 local."""
    descs = ["Cerah", "Cerah Berawan", "Hujan Sedang", "Hujan Ringan", "Berawan", "Cerah"]
    monkeypatch.setattr(b.requests, "get", lambda *a, **k: FakeResp(payload(series(descs))))
    monkeypatch.setattr(b, "load_wilayah", lambda *a, **k: db)
    monkeypatch.setattr(b, "region_now", lambda flat, now_utc=None: datetime(2026, 8, 20, 13, 30))


def test_rain_text_output(wired, capsys):
    assert b.main(["--code", CODE, "--rain"]) == 0
    out = capsys.readouterr().out
    assert "Rain outlook for Ubud, Ubud, KAB. GIANYAR, BALI" in out
    assert "Rain expected from 15:00" in out and "Hujan Sedang (Moderate Rain)" in out
    assert "\u2190 now" in out and "2 of " in out


def test_rain_json_output(wired, capsys):
    assert b.main(["--code", CODE, "--rain", "6", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["rain"]["window_hours"] == 6 and data["rain"]["will_rain"] is True
    assert data["rain"]["starts"] == "2026-08-20 15:00:00"
    assert data["location"]["code"] == CODE


def test_bare_rain_flag_uses_default_window_and_does_not_eat_next_flag():
    args = b.build_parser().parse_args(["--rain", "--json"])
    assert args.rain == b.DEFAULT_RAIN_HOURS and args.json
    assert b.build_parser().parse_args(["--rain", "9"]).rain == 9
    assert b.build_parser().parse_args([]).rain is None


def test_oneline(wired, capsys):
    assert b.main(["--code", CODE, "--oneline"]) == 0
    out = capsys.readouterr().out
    # 13:30 -> the 12:00 slot ("Cerah Berawan") is the one in effect
    assert out == "Ubud: 29\u00b0C Partly Cloudy, wind 5 km/h E | rain 15:00 (in 1h 30m)\n"
    assert out.count("\n") == 1


def test_oneline_with_rain_is_rain_only(wired, capsys):
    assert b.main(["--code", CODE, "--oneline", "--rain", "6"]) == 0
    assert capsys.readouterr().out == "Ubud: rain 15:00 (in 1h 30m)\n"


def test_oneline_dry(monkeypatch, db, capsys):
    monkeypatch.setattr(b.requests, "get", lambda *a, **k: FakeResp(payload(series(["Cerah"] * 6))))
    monkeypatch.setattr(b, "load_wilayah", lambda *a, **k: db)
    monkeypatch.setattr(b, "region_now", lambda flat, now_utc=None: datetime(2026, 8, 20, 13, 30))
    b.main(["--code", CODE, "--oneline"])
    assert capsys.readouterr().out.strip().endswith("| no rain forecast (12h)")


def test_oneline_stale_data(monkeypatch, db, capsys):
    monkeypatch.setattr(b.requests, "get", lambda *a, **k: FakeResp(payload(series(["Cerah"] * 3))))
    monkeypatch.setattr(b, "load_wilayah", lambda *a, **k: db)
    monkeypatch.setattr(b, "region_now", lambda flat, now_utc=None: datetime(2026, 9, 1, 0, 0))
    b.main(["--code", CODE, "--oneline"])
    assert capsys.readouterr().out == "Ubud: forecast out of date\n"


def test_oneline_marks_offline_copy(wired, monkeypatch, capsys):
    b.main(["--code", CODE, "--oneline"])  # populate cache
    capsys.readouterr()
    entry_path = b._cache_path(CODE)
    entry = json.load(open(entry_path))
    entry["fetched_at"] -= 7200
    json.dump(entry, open(entry_path, "w"))

    def boom(*a, **k):
        raise requests.exceptions.ConnectionError("down")
    monkeypatch.setattr(b.requests, "get", boom)
    assert b.main(["--code", CODE, "--oneline"]) == 0
    assert "(offline; saved 2h ago)" in capsys.readouterr().out


def test_oneline_is_a_single_line_with_search(wired, capsys, monkeypatch, db):
    monkeypatch.setattr(b, "load_wilayah", lambda *a, **k: db)
    assert b.main(["--search", "ubud", "--yes", "--oneline"]) == 0
    assert capsys.readouterr().out.count("\n") == 1


@pytest.mark.parametrize("argv", [
    ["--oneline", "--json"],
    ["--full", "--rain"],
    ["--full", "--oneline"],
    ["--rain", "0"],
    ["--rain", "73"],
])
def test_conflicting_or_invalid_flags_are_usage_errors(argv, capsys):
    with pytest.raises(SystemExit) as exc:
        b.main(["--code", CODE, *argv])
    assert exc.value.code == 2
    assert capsys.readouterr().err


def test_refresh_flag_reaches_the_network(wired, monkeypatch, capsys):
    calls = counting_get(monkeypatch)
    b.main(["--code", CODE, "--oneline"])
    b.main(["--code", CODE, "--oneline"])
    assert len(calls) == 1
    b.main(["--code", CODE, "--oneline", "--refresh"])
    assert len(calls) == 2


def test_missing_fields_print_cleanly_not_as_None():
    """Live BMKG data had vs_text = None for some slots."""
    text = b.format_block(slot("2026-08-20 09:00:00", "2026-08-20 01:00:00", vs_text=None, t=None))
    assert "None" not in text
    assert "Visibility  : not reported" in text and "Temperature : ?" in text


# ====================================================== real BMKG data (captured live)
REAL_SLOT = {
    "datetime": "2026-10-24T13:00:00Z", "t": 25, "tcc": 93, "tp": 0.1, "weather": 3,
    "weather_desc": "Berawan", "weather_desc_en": "Mostly Cloudy", "wd_deg": 132, "wd": "E",
    "wd_to": "W", "ws": 3.7, "hu": 90, "vs": None, "vs_text": None, "time_index": "11-12",
    "analysis_date": "2026-10-24T00:00:00",
    "image": "https://api-apps.bmkg.go.id/storage/icon/cuaca/berawan-pm.svg",
    "utc_datetime": "2026-10-24 13:00:00", "local_datetime": "2026-10-24 21:00:00",
}


def test_real_slot_formats_without_none_and_with_bmkg_english():
    text = b.format_block(REAL_SLOT)
    assert "Berawan (Mostly Cloudy)" in text
    assert "Precip (tp) : 0.1 mm" in text
    assert "Visibility  : not reported" in text and "None" not in text


def test_real_slot_json_dict():
    d = b.block_to_dict(REAL_SLOT)
    assert d["weather_desc_en"] == "Mostly Cloudy" and d["precipitation_mm"] == 0.1
    assert d["visibility"] is None and d["temperature_c"] == 25


def test_real_slot_timezone_offset_is_detected():
    assert b.parse_utc_dt(REAL_SLOT) == datetime(2026, 10, 24, 13, 0)
    # 12:34 UTC is 20:34 in WITA (UTC+8), whatever this machine's own timezone is
    assert b.region_now([REAL_SLOT], now_utc=datetime(2026, 10, 24, 12, 34)) == datetime(2026, 10, 24, 20, 34)


def test_trace_amount_under_cloudy_category_is_not_rain():
    assert not b.slot_is_wet(REAL_SLOT)


def test_bmkg_english_preferred_but_table_is_fallback():
    assert b.translate_weather("Berawan", "Mostly Cloudy") == "Berawan (Mostly Cloudy)"
    assert b.translate_weather("Berawan", "Totally Different") == "Berawan (Totally Different)"
    assert b.translate_weather("Berawan") == "Berawan (Mostly Cloudy)"      # fallback table
    assert b.translate_weather("Cerah Berawan", "") == "Cerah Berawan (Partly Cloudy)"
    assert b.translate_weather("Something New") == "Something New"
    assert b.weather_en("Something New") is None


@pytest.mark.parametrize("tp,wet", [(None, False), (0.1, False), (0.99, False), (1.0, True),
                                    (12.5, True), ("2.0", True), ("n/a", False)])
def test_dry_category_becomes_wet_by_amount(tp, wet):
    assert b.slot_is_wet({"weather_desc": "Berawan", "tp": tp}) is wet


def test_rain_category_is_wet_even_with_zero_or_missing_amount():
    assert b.slot_is_wet({"weather_desc": "Hujan Ringan", "tp": 0})
    assert b.slot_is_wet({"weather_desc": "Hujan Ringan"})


def with_tp(slots, tps):
    for sl, tp in zip(slots, tps):
        sl["tp"] = tp
    return slots


def test_rain_detected_from_amount_alone():
    slots = with_tp(series(["Cerah", "Berawan", "Berawan", "Cerah"]), [0, 0.2, 4.0, 0])
    an = b.analyze_rain(slots, NOW, 24)
    assert an["will_rain"] and an["starts"] == "2026-08-20 15:00:00"
    assert an["ends"] == "2026-08-20 18:00:00"


def test_total_precipitation_and_none_handling():
    slots = with_tp(series(["Cerah", "Hujan Sedang", "Hujan Ringan", "Cerah"]), [0, 3.25, 1.0, None])
    assert b.analyze_rain(slots, NOW, 24)["total_precipitation_mm"] == 4.2  # 3.25 + 1.0, rounded
    no_data = series(["Cerah", "Hujan Sedang"])
    assert b.analyze_rain(no_data, NOW, 24)["total_precipitation_mm"] is None


def test_heaviest_breaks_category_ties_by_amount():
    slots = with_tp(series(["Cerah", "Hujan Sedang", "Cerah", "Hujan Sedang"]), [0, 1.5, 0, 9.0])
    an = b.analyze_rain(slots, NOW, 24)
    assert an["heaviest"]["datetime"] == "2026-08-20 18:00:00" and an["heaviest"]["precipitation_mm"] == 9.0


def test_rain_output_shows_amounts(monkeypatch, db, capsys):
    slots = with_tp(series(["Cerah", "Cerah Berawan", "Hujan Sedang", "Berawan"]), [0, 0, 4.5, 0.3])
    slots[2]["weather_desc_en"] = "Moderate Rain"
    monkeypatch.setattr(b.requests, "get", lambda *a, **k: FakeResp(payload(slots)))
    monkeypatch.setattr(b, "load_wilayah", lambda *a, **k: db)
    monkeypatch.setattr(b, "region_now", lambda f, now_utc=None: datetime(2026, 8, 20, 13, 30))
    assert b.main(["--code", CODE, "--rain"]) == 0
    out = capsys.readouterr().out
    assert "Hujan Sedang (Moderate Rain)  4.5 mm" in out
    assert "tp figures add up to 4.8 mm over the window" in out
    assert "not in BMKG's API documentation" in out
    assert "0.3 mm" in out  # trace amounts are still shown, just not called rain


def test_full_output_survives_missing_precipitation(capsys):
    b.print_full_forecast([REAL_SLOT, dict(REAL_SLOT, tp=None, local_datetime="2026-10-24 00:00:00")])
    out = capsys.readouterr().out
    assert "None" not in out and "rain  0.1mm" in out


# ====================================================== forecast age & honest wording
def test_forecast_issued_and_age():
    assert b.forecast_issued([REAL_SLOT]) == datetime(2026, 10, 24, 0, 0)
    note = b.issued_note([REAL_SLOT], now_utc=datetime(2026, 10, 24, 12, 34))
    assert note == "BMKG forecast issued 24 Oct 00:00 UTC (12h 34m ago)."


def test_issued_note_absent_when_bmkg_omits_it():
    assert b.forecast_issued([dict(REAL_SLOT, analysis_date=None)]) is None
    assert b.issued_note([dict(REAL_SLOT, analysis_date="garbage")]) is None
    assert b.issued_note([]) is None


def dry_cli(monkeypatch, db):
    slots = series(["Cerah Berawan", "Cerah", "Cerah", "Cerah"], start="2026-08-20 15:00:00")
    for sl in slots:
        sl["analysis_date"] = "2026-08-20T00:00:00"
    monkeypatch.setattr(b.requests, "get", lambda *a, **k: FakeResp(payload(slots)))
    monkeypatch.setattr(b, "load_wilayah", lambda *a, **k: db)
    monkeypatch.setattr(b, "region_now", lambda f, now_utc=None: datetime(2026, 8, 20, 13, 30))


def test_dry_rain_output_states_its_limits(monkeypatch, db, capsys):
    dry_cli(monkeypatch, db)
    assert b.main(["--code", CODE, "--rain"]) == 0
    out = capsys.readouterr().out
    assert "No rain forecast in the next 48 hours." in out
    assert "one weather snapshot per 3 hours" in out and "right now" in out
    assert "BMKG forecast issued 20 Aug 00:00 UTC" in out


def test_rainy_output_has_no_dry_caveat(wired, capsys):
    b.main(["--code", CODE, "--rain"])
    assert "one weather snapshot per 3 hours" not in capsys.readouterr().out


def test_default_view_and_json_show_issue_time(monkeypatch, db, capsys):
    dry_cli(monkeypatch, db)
    b.main(["--code", CODE])
    assert "BMKG forecast issued 20 Aug 00:00 UTC" in capsys.readouterr().out
    b.main(["--code", CODE, "--json"])
    assert json.loads(capsys.readouterr().out)["forecast_issued_utc"] == "2026-08-20T00:00:00Z"
    b.main(["--code", CODE, "--rain", "--json"])
    assert json.loads(capsys.readouterr().out)["forecast_issued_utc"] == "2026-08-20T00:00:00Z"


def test_default_window_covers_tomorrow_evening():
    """Regression: at 19:23 a 24h window ended before Tuesday 20:00/23:00 slots, so
    BMKG's 'light rain tomorrow' was reported as 'no rain'."""
    t0 = datetime(2026, 10, 26, 20, 0)
    from datetime import timedelta
    slots = []
    for i in range(24):
        loc = t0 + timedelta(hours=3 * i)
        wet = loc == datetime(2026, 10, 27, 23, 0)
        slots.append(slot(loc.strftime(b.DATETIME_FMT), (loc - timedelta(hours=8)).strftime(b.DATETIME_FMT),
                          weather_desc="Hujan Ringan" if wet else "Cerah Berawan"))
    now = datetime(2026, 10, 26, 19, 23)
    assert b.DEFAULT_RAIN_HOURS == 48
    assert b.analyze_rain(slots, now, 24)["will_rain"] is False   # the old default's blind spot
    an = b.analyze_rain(slots, now, b.DEFAULT_RAIN_HOURS)
    assert an["will_rain"] and an["starts"] == "2026-10-27 23:00:00"


# ====================================================== BMKG nowcast warnings
FIXTURE_FEED = os.path.join(os.path.dirname(__file__), "fixtures", "nowcast-feed-en.xml")


def real_feed_text():
    with open(FIXTURE_FEED, encoding="utf-8") as f:
        return f.read()


def feed_xml(*items):
    """Minimal BMKG-style RSS. items: (title, description) pairs."""
    body = "".join(
        f"<item><title>{t}</title><link>https://example.test/{n}_alert.xml</link>"
        f"<description>{d}</description><pubDate>Thu, 20 Aug 2026 13:00:00 +0800</pubDate></item>"
        for n, (t, d) in enumerate(items))
    return f'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>x</title>{body}</channel></rss>'


def storm_desc(districts, start="20 August 2026, 13:00 WITA", end="20 August 2026, 15:00 WITA", province="Bali"):
    return (f"Thunderstorms and heavy rainfall are forecasted to occur starting from {start} in parts of "
            f"{province} especially in: {districts}.\n These conditions may lead to reduced visibility.\n "
            f"Conditions are expected to gradually improve by {end}.")


def test_parse_alert_time():
    assert b.parse_alert_time("12 October 2025, 15:35 WITA") == (datetime(2025, 10, 12, 15, 35), "WITA")
    assert b.parse_alert_time("1 January 2026, 06:05 WIB") == (datetime(2026, 1, 1, 6, 5), "WIB")
    assert b.parse_alert_time("3 May 2026 09:00") == (datetime(2026, 5, 3, 9, 0), None)
    for bad in ("", None, "nonsense", "31 February 2025, 10:00 WIB", "12 Octobre 2025, 15:35 WIB"):
        assert b.parse_alert_time(bad) == (None, None)


def test_parse_official_sample_feed():
    """BMKG's own sample file starts with a blank line before <?xml ?>."""
    assert real_feed_text().startswith("\n<?xml")
    alerts = b.parse_alert_feed(real_feed_text())
    assert len(alerts) == 5
    bali = next(a for a in alerts if a["province"] == "Bali")
    assert bali["event"] == "Thunderstorm This Evening"
    assert bali["districts"] == ["Busungbiu", "Jembrana", "Negara", "Pekutatan", "Pupuan", "Seririt"]
    assert bali["starts"] == datetime(2025, 10, 12, 15, 35) and bali["ends"] == datetime(2025, 10, 12, 17, 35)
    assert bali["timezone"] == "WITA" and bali["link"].endswith("CBL20251012002_alert.xml")
    assert {a["province"] for a in alerts} == {"Bali", "Riau", "Kep. Riau", "DI Yogyakarta", "Nusa Tenggara Barat"}


def test_parse_tolerates_bom_and_whitespace_and_empty_feed():
    xml = feed_xml(("Thunderstorm in Bali", storm_desc("Ubud")))
    assert len(b.parse_alert_feed("\ufeff \n\n" + xml)) == 1
    assert b.parse_alert_feed(feed_xml()) == []        # valid feed, nothing active


@pytest.mark.parametrize("bad", ["", "<html><body>Maintenance</body></html>", "not xml at all",
                                 '<?xml version="1.0"?><feed></feed>'])
def test_parse_rejects_non_feeds(bad):
    with pytest.raises(b.BmkgNetworkError):
        b.parse_alert_feed(bad)


def test_parse_district_names_with_punctuation_and_odd_items():
    desc = storm_desc("Bl. Limbangan, Sidua'Ori, Cipeunduey")
    a = b.parse_alert_feed(feed_xml(("Thunderstorm This Afternoon in Jawa Barat", desc)))[0]
    assert a["districts"] == ["Bl. Limbangan", "Sidua'Ori", "Cipeunduey"]
    odd = b.parse_alert_feed(feed_xml(("Severe weather", "No structure here at all.")))[0]
    assert odd["province"] == "" and odd["districts"] == [] and odd["starts"] is None and odd["ends"] is None


NOW_BALI = datetime(2025, 10, 12, 16, 0)


def real_alerts():
    return b.parse_alert_feed(real_feed_text())


def test_match_district_in_alert_vs_elsewhere_in_province():
    cov, elsewhere = b.match_alerts(real_alerts(), {"province": "BALI", "district": "Negara"}, NOW_BALI)
    assert [a["province"] for a in cov] == ["Bali"] and elsewhere == []
    cov, elsewhere = b.match_alerts(real_alerts(), {"province": "Bali", "district": "Gianyar"}, NOW_BALI)
    assert cov == [] and len(elsewhere) == 1            # Bali has a warning, but not for Gianyar


def test_match_ignores_other_provinces_and_missing_place():
    assert b.match_alerts(real_alerts(), {"province": "Aceh", "district": "Gianyar"}, NOW_BALI) == ([], [])
    assert b.match_alerts(real_alerts(), {}, NOW_BALI) == ([], [])
    assert b.match_alerts(real_alerts(), None, NOW_BALI) == ([], [])
    # no district known: nothing can be 'covering', but the province's warnings are still reported
    cov, elsewhere = b.match_alerts(real_alerts(), {"province": "Bali"}, NOW_BALI)
    assert cov == [] and len(elsewhere) == 1


@pytest.mark.parametrize("district", ["Negara", "NEGARA", "negara", " Negara "])
def test_district_matching_ignores_case_and_spacing(district):
    assert len(b.match_alerts(real_alerts(), {"province": "BALI", "district": district}, NOW_BALI)[0]) == 1


@pytest.mark.parametrize("district", ["Bl. Limbangan", "BL LIMBANGAN", "bl.limbangan", "Bl.  Limbangan"])
def test_district_matching_ignores_punctuation(district):
    alerts = b.parse_alert_feed(feed_xml(("Thunderstorm in Jawa Barat", storm_desc("Bl. Limbangan, Cisarua", province="Jawa Barat"))))
    now = datetime(2026, 8, 20, 14, 0)
    assert len(b.match_alerts(alerts, {"province": "Jawa Barat", "district": district}, now)[0]) == 1


def test_province_spellings_match_but_riau_is_not_kep_riau():
    alerts = real_alerts()
    riau = [a for a in alerts if a["province"] == "Riau"][0]["districts"][0]
    kep = [a for a in alerts if a["province"] == "Kep. Riau"][0]["districts"][0]
    now = datetime(2025, 10, 12, 16, 0)
    assert len(b.match_alerts(alerts, {"province": "Riau", "district": riau}, now)[0]) == 1
    assert b.match_alerts(alerts, {"province": "Riau", "district": kep}, now)[0] == []   # no cross-talk
    assert len(b.match_alerts(alerts, {"province": "Kepulauan Riau", "district": kep}, now)[0]) == 1
    ygy = [a for a in alerts if a["province"] == "DI Yogyakarta"][0]["districts"][0]
    assert len(b.match_alerts(alerts, {"province": "Daerah Istimewa Yogyakarta", "district": ygy}, now)[0]) == 1


def test_ended_alerts_are_dropped_and_upcoming_are_kept():
    place = {"province": "Bali", "district": "Negara"}
    assert b.match_alerts(real_alerts(), place, datetime(2025, 10, 12, 17, 36)) == ([], [])
    cov, _ = b.match_alerts(real_alerts(), place, datetime(2025, 10, 12, 15, 0))
    assert len(cov) == 1 and b.alert_state(cov[0], datetime(2025, 10, 12, 15, 0)) == "upcoming"


def test_alert_crosses_midnight_without_changing_original():
    alert = dict(starts=datetime(2026, 8, 20, 23, 45), ends=None, timezone="WIB")
    offset = b._region_offset(SLOTS)
    local = b._local_alert(alert, offset)
    assert local["starts"] == datetime(2026, 8, 21, 0, 45)
    assert local["ends"] is None
    assert alert["starts"] == datetime(2026, 8, 20, 23, 45)
    assert b._local_alert(alert, None) == alert
    unzoned = dict(alert, timezone=None)
    assert b._local_alert(unzoned, offset) == unzoned


def test_alert_phrase():
    a = real_alerts()[[x["province"] for x in real_alerts()].index("Bali")]
    assert b.alert_phrase(a, datetime(2025, 10, 12, 16, 0)) == \
        "active since 15:35, expected to improve by 17:35 (in 1h 35m)"
    assert b.alert_phrase(a, datetime(2025, 10, 12, 15, 0)) == \
        "starts 15:35 (in 35 min), expected to improve by 17:35 (in 2h 35m)"
    no_times = dict(a, starts=None, ends=None)
    assert b.alert_phrase(no_times, NOW_BALI) == "active"


# ---- fetching and caching the feed
class FeedResp:
    status_code = 200

    def __init__(self, text, status=200):
        self.content, self.status_code = text.encode("utf-8"), status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(f"{self.status_code}", response=self)


def test_feed_cached_for_ttl_then_refetched(live_alerts, monkeypatch):
    calls = []
    monkeypatch.setattr(b.requests, "get", lambda url, **k: calls.append(url) or FeedResp(real_feed_text()))
    a1, age1 = b.load_alerts(now=1000.0)
    a2, age2 = b.load_alerts(now=1000.0 + 120)
    assert len(calls) == 1 and age1 is None and age2 == 120 and len(a1) == len(a2) == 5
    b.load_alerts(now=1000.0 + b.ALERT_CACHE_TTL_SECONDS + 1)
    assert len(calls) == 2
    b.load_alerts(refresh=True, now=1000.0 + b.ALERT_CACHE_TTL_SECONDS + 2)
    assert len(calls) == 3


def test_feed_falls_back_to_second_url(live_alerts, monkeypatch):
    seen = []

    def fake(url, **k):
        seen.append(url)
        if url == b.ALERT_FEED_URLS[0]:
            return FeedResp("<html>not found</html>")        # 200 but not a feed
        return FeedResp(real_feed_text())
    monkeypatch.setattr(b.requests, "get", fake)
    assert len(b.load_alerts()[0]) == 5 and seen == list(b.ALERT_FEED_URLS)


def test_feed_failure_raises_and_never_serves_stale_warnings(live_alerts, monkeypatch):
    monkeypatch.setattr(b.requests, "get", lambda url, **k: FeedResp(real_feed_text()))
    b.load_alerts(now=1000.0)                                   # populate cache

    def boom(url, **k):
        raise requests.exceptions.ConnectionError("down")
    monkeypatch.setattr(b.requests, "get", boom)
    with pytest.raises(b.BmkgNetworkError):
        b.load_alerts(now=1000.0 + 3600)                        # expired cache is NOT used


def test_corrupt_alert_cache_is_ignored(live_alerts, monkeypatch):
    calls = []
    monkeypatch.setattr(b.requests, "get", lambda url, **k: calls.append(url) or FeedResp(real_feed_text()))
    b.load_alerts(now=1000.0)
    with open(b._alert_cache_path(), "w") as f:
        f.write("{broken")
    assert len(b.load_alerts(now=1001.0)[0]) == 5 and len(calls) == 2


# ---- CLI
LOKASI = {"desa": "Ubud", "kecamatan": "Ubud", "kotkab": "KAB. GIANYAR", "provinsi": "BALI",
          "lat": "-8.5069", "lon": 115.2625}


def routed(monkeypatch, db, feed=None, feed_error=None):
    """Fake network: forecast for BMKG_URL, `feed` text (or error) for the warning feed."""
    slots = series(["Cerah", "Cerah Berawan", "Hujan Sedang", "Berawan"])
    fc_payload = {"lokasi": LOKASI, "data": [{"cuaca": [slots]}]}
    feed_calls = []

    def fake(url, **k):
        if "alerts/nowcast" in url:
            feed_calls.append(url)
            if feed_error:
                raise feed_error
            return FeedResp(feed)
        return FakeResp(fc_payload)
    monkeypatch.setattr(b.requests, "get", fake)
    monkeypatch.setattr(b, "load_wilayah", lambda *a, **k: db)
    monkeypatch.setattr(b, "region_now", lambda f, now_utc=None: datetime(2026, 8, 20, 13, 30))
    return feed_calls


UBUD_STORM = feed_xml(("Thunderstorm This Afternoon in Bali", storm_desc("Mas, Ubud, Sukawati")))
NO_UBUD_STORM = feed_xml(("Thunderstorm This Afternoon in Bali", storm_desc("Negara, Pupuan")))


def test_alerts_command_when_warning_covers_you(live_alerts, monkeypatch, db, capsys):
    routed(monkeypatch, db, UBUD_STORM)
    assert b.main(["--code", CODE, "--alerts"]) == 0
    out = capsys.readouterr().out
    assert "Thunderstorm This Afternoon in Bali" in out
    assert "active since 13:00, expected to improve by 15:00 (in 1h 30m)" in out
    assert "Your district (Ubud) is in the affected area." in out
    assert "No active BMKG warning" not in out and "Source: BMKG nowcast" in out


@pytest.mark.parametrize("zone, state, start, end", [
    ("WIB", "upcoming", "14:00", "16:00"),
    ("WITA", "active", "13:00", "15:00"),
    ("WIT", "active", "12:00", "14:00"),
])
def test_alerts_in_forecast_timezone(live_alerts, monkeypatch, db, capsys, zone, state, start, end):
    routed(monkeypatch, db, UBUD_STORM.replace("WITA", zone))  # now is 13:30 WITA
    assert b.main(["--code", CODE, "--alerts", "--json"]) == 0
    alert, = json.loads(capsys.readouterr().out)["alerts"]["covering_your_district"]
    assert alert["state"] == state
    assert alert["timezone"] == "WITA"
    assert alert["starts"] == f"2026-08-20 {start}:00"
    assert alert["ends"] == f"2026-08-20 {end}:00"


def test_expired_alert_from_eastern_zone(live_alerts, monkeypatch, db, capsys):
    desc = storm_desc("Ubud", start="20 August 2026, 12:00 WIT", end="20 August 2026, 14:00 WIT")
    routed(monkeypatch, db, feed_xml(("Thunderstorm This Afternoon in Bali", desc)))
    assert b.main(["--code", CODE, "--alerts"]) == 0
    assert "No active BMKG warning covers Ubud" in capsys.readouterr().out


def test_alerts_command_when_warning_is_elsewhere_in_province(live_alerts, monkeypatch, db, capsys):
    routed(monkeypatch, db, NO_UBUD_STORM)
    assert b.main(["--code", CODE, "--alerts"]) == 0
    out = capsys.readouterr().out
    assert "No active BMKG warning covers Ubud (BALI)." in out
    assert "Active warnings elsewhere in BALI: Negara, Pupuan (until about 15:00)." in out
    assert "does not mean it won't rain" in out


def test_alerts_command_with_nothing_active(live_alerts, monkeypatch, db, capsys):
    routed(monkeypatch, db, feed_xml())
    assert b.main(["--code", CODE, "--alerts"]) == 0
    out = capsys.readouterr().out
    assert "No active BMKG warning covers Ubud" in out and "elsewhere" not in out


def test_alerts_json(live_alerts, monkeypatch, db, capsys):
    routed(monkeypatch, db, UBUD_STORM)
    assert b.main(["--code", CODE, "--alerts", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    cov = data["alerts"]["covering_your_district"]
    assert len(cov) == 1 and cov[0]["state"] == "active" and cov[0]["ends"] == "2026-08-20 15:00:00"
    assert data["alerts"]["district"] == "Ubud" and data["alerts"]["elsewhere_in_province"] == []
    assert "does not mean it won't rain" in data["alerts"]["note"]


def test_alerts_command_feed_down_is_a_clean_error(live_alerts, monkeypatch, db, capsys):
    routed(monkeypatch, db, feed_error=requests.exceptions.ConnectionError("down"))
    assert b.main(["--code", CODE, "--alerts", "--json"]) == 1
    assert "warning feed" in json.loads(capsys.readouterr().out)["error"]
    assert b.main(["--code", CODE, "--alerts"]) == 1
    assert "warning feed" in capsys.readouterr().err


@pytest.mark.parametrize("extra", [["--full"], ["--oneline"], ["--rain"], ["--no-alerts"]])
def test_alerts_flag_conflicts(extra, capsys):
    with pytest.raises(SystemExit) as exc:
        b.main(["--code", CODE, "--alerts", *extra])
    assert exc.value.code == 2


def test_rain_output_shows_warning_covering_you(live_alerts, monkeypatch, db, capsys):
    routed(monkeypatch, db, UBUD_STORM)
    assert b.main(["--code", CODE, "--rain"]) == 0
    out = capsys.readouterr().out
    assert ("BMKG warning: Thunderstorm This Afternoon: active since 13:00, "
            "expected to improve by 15:00 (in 1h 30m).") in out
    assert out.index("BMKG warning") < out.index("Rain expected")


def test_rain_output_has_no_warning_line_for_other_districts(live_alerts, monkeypatch, db, capsys):
    routed(monkeypatch, db, NO_UBUD_STORM)
    b.main(["--code", CODE, "--rain"])
    assert "BMKG warning" not in capsys.readouterr().out


def test_oneline_appends_warning(live_alerts, monkeypatch, db, capsys):
    routed(monkeypatch, db, UBUD_STORM)
    b.main(["--code", CODE, "--oneline"])
    out = capsys.readouterr().out
    assert out.endswith(" | \u26a0 Thunderstorm This Afternoon until 15:00\n") and out.count("\n") == 1
    b.main(["--code", CODE, "--oneline", "--rain", "6"])
    assert capsys.readouterr().out.rstrip().endswith("\u26a0 Thunderstorm This Afternoon until 15:00")


def test_oneline_upcoming_warning(live_alerts, monkeypatch, db, capsys):
    soon = feed_xml(("Thunderstorm This Evening in Bali",
                     storm_desc("Ubud", start="20 August 2026, 14:00 WITA", end="20 August 2026, 16:00 WITA")))
    routed(monkeypatch, db, soon)
    b.main(["--code", CODE, "--oneline"])
    assert capsys.readouterr().out.rstrip().endswith("\u26a0 Thunderstorm This Evening from 14:00")


def test_flaky_warning_feed_never_breaks_the_forecast(live_alerts, monkeypatch, db, capsys):
    routed(monkeypatch, db, feed_error=requests.exceptions.ConnectionError("down"))
    for argv in (["--rain"], ["--oneline"], ["--rain", "--json"]):
        assert b.main(["--code", CODE, *argv]) == 0
        out, err = capsys.readouterr()
        assert "warning" not in out.lower() and err == ""
    b.main(["--code", CODE, "--rain", "--json"])
    assert "warnings" not in json.loads(capsys.readouterr().out)    # absent = check not done


def test_no_alerts_flag_skips_the_extra_request(live_alerts, monkeypatch, db, capsys):
    feed_calls = routed(monkeypatch, db, UBUD_STORM)
    b.main(["--code", CODE, "--rain", "--no-alerts"])
    b.main(["--code", CODE, "--oneline", "--no-alerts"])
    b.main(["--code", CODE, "--rain", "--json", "--no-alerts"])
    out = capsys.readouterr().out
    assert feed_calls == [] and "warning" not in out.lower()


def test_rain_json_warnings_key(live_alerts, monkeypatch, db, capsys):
    routed(monkeypatch, db, UBUD_STORM)
    b.main(["--code", CODE, "--rain", "--json"])
    w = json.loads(capsys.readouterr().out)["warnings"]
    assert len(w) == 1 and w[0]["event"] == "Thunderstorm This Afternoon" and w[0]["state"] == "active"
    routed(monkeypatch, db, NO_UBUD_STORM)
    b.main(["--code", CODE, "--rain", "--json", "--refresh"])
    assert json.loads(capsys.readouterr().out)["warnings"] == []   # check done, nothing covers you


# ---- forecast now carries the place, and old caches still work
def test_forecast_carries_and_caches_place(monkeypatch):
    monkeypatch.setattr(b.requests, "get", lambda *a, **k: FakeResp({"lokasi": LOKASI, "data": [{"cuaca": [SLOTS]}]}))
    fc = b.load_forecast(CODE, now=1000.0)
    assert fc.place == {"province": "BALI", "regency": "KAB. GIANYAR", "district": "Ubud", "village": "Ubud",
                        "lat": -8.5069, "lon": 115.2625}
    assert b.load_forecast(CODE, now=1100.0).place == fc.place      # from the cache


def test_old_cache_entries_without_place_fall_back_to_the_label(monkeypatch):
    monkeypatch.setattr(b.requests, "get", lambda *a, **k: FakeResp(payload(SLOTS)))
    b.load_forecast(CODE, now=1000.0)
    path = b._cache_path(CODE)
    entry = json.load(open(path))
    entry.pop("place")
    json.dump(entry, open(path, "w"))
    place = b.load_forecast(CODE, now=1100.0).place
    assert place["district"] == "Ubud" and place["province"] == "BALI"
    assert b.place_from_label("garbage") == {} and b.place_from_label("") == {}


# ====================================================== rain must show in the default report
# Real report: the default view showed only 13:00 and tomorrow 07:00 (both "Berawan") while
# BMKG forecast light rain at 16:00, 19:00 and 01:00. Data below is from that user's --full run.
USER_SLOTS_RAW = [
    # (local datetime, BMKG weather_desc, BMKG weather_desc_en, temp, tp)
    ("2026-11-11 13:00:00", "Berawan", "Mostly Cloudy", 31, 0),
    ("2026-11-11 16:00:00", "Hujan Ringan", "Light Rain", 27, 3.3),
    ("2026-11-11 19:00:00", "Hujan Ringan", "Light Rain", 25, 2.0),
    ("2026-11-11 22:00:00", "Cerah", "Sunny", 24, 0),
    ("2026-11-12 01:00:00", "Hujan Ringan", "Light Rain", 24, 2.0),
    ("2026-11-12 04:00:00", "Berawan", "Mostly Cloudy", 23, 0),
    ("2026-11-12 07:00:00", "Berawan", "Mostly Cloudy", 25, 0),
    ("2026-11-12 10:00:00", "Cerah Berawan", "Partly Cloudy", 29, 0),
    ("2026-11-12 13:00:00", "Cerah", "Sunny", 31, 0),
    ("2026-11-12 16:00:00", "Cerah", "Sunny", 29, 0),
    ("2026-11-12 19:00:00", "Berawan", "Mostly Cloudy", 26, 0),
    ("2026-11-12 22:00:00", "Cerah Berawan", "Partly Cloudy", 26, 0),
    ("2026-11-13 01:00:00", "Cerah Berawan", "Partly Cloudy", 25, 0),
    ("2026-11-13 10:00:00", "Cerah", "Sunny", 30, 0),
]


def user_slots(raw=USER_SLOTS_RAW):
    from datetime import timedelta
    out = []
    for loc, desc, en, temp, tp in raw:
        dt = datetime.strptime(loc, b.DATETIME_FMT)
        out.append(slot(loc, (dt - timedelta(hours=8)).strftime(b.DATETIME_FMT), weather_desc=desc,
                        weather_desc_en=en, t=temp, tp=tp, analysis_date="2026-11-11T00:00:00"))
    return out


@pytest.fixture
def user_cli(monkeypatch, db):
    """The reporter's situation: Abianbase, 12:54 local on 11 Nov 2026."""
    lokasi = {"desa": "Abianbase", "kecamatan": "Gianyar", "kotkab": "KAB. GIANYAR", "provinsi": "Bali"}
    monkeypatch.setattr(b.requests, "get",
                        lambda *a, **k: FakeResp({"lokasi": lokasi, "data": [{"cuaca": [user_slots()]}]}))
    monkeypatch.setattr(b, "load_wilayah", lambda *a, **k: db)
    monkeypatch.setattr(b, "region_now", lambda f, now_utc=None: datetime(2026, 11, 11, 12, 54))


def test_regression_default_view_mentions_rain(user_cli, capsys):
    assert b.main(["--code", CODE]) == 0
    out = capsys.readouterr().out
    assert "RAIN OUTLOOK (next 48 h):" in out
    assert "Rain expected from 16:00" in out and "until about 22:00" in out
    assert "Again from 01:00 tomorrow until about 04:00 tomorrow." in out
    assert "Heaviest: Hujan Ringan (Light Rain) at 16:00" in out
    # the outlook comes first, and the two familiar blocks are still there
    assert out.index("RAIN OUTLOOK") < out.index("NEXT UPCOMING FORECAST") < out.index("TOMORROW MORNING FORECAST")


def test_default_view_when_dry(monkeypatch, db, capsys):
    dry_cli(monkeypatch, db)
    b.main(["--code", CODE])
    out = capsys.readouterr().out
    assert "RAIN OUTLOOK (next 48 h):" in out and "No rain forecast in the next 48 hours." in out


def test_full_view_has_outlook_and_marks_only_rainy_slots(user_cli, capsys):
    b.main(["--code", CODE, "--full"])
    out = capsys.readouterr().out
    assert "RAIN OUTLOOK (next 72 h):" in out and "Rain expected from 16:00" in out
    wet = [ln for ln in out.splitlines() if "Hujan Ringan" in ln and "°C" in ln]
    dry = [ln for ln in out.splitlines() if "°C" in ln and "Hujan" not in ln]
    assert len(wet) == 3 and all("\U0001F327" in ln for ln in wet)
    assert dry and not any("\U0001F327" in ln for ln in dry)


def test_stale_default_view_shows_warning_not_outlook(monkeypatch, db, capsys):
    dry_cli(monkeypatch, db)
    monkeypatch.setattr(b, "region_now", lambda f, now_utc=None: datetime(2026, 9, 1, 0, 0))
    assert b.main(["--code", CODE]) == 0
    out = capsys.readouterr().out
    assert "out of date" in out and "RAIN OUTLOOK" not in out


def test_default_json_has_rain_outlook_without_slot_list(user_cli, capsys):
    b.main(["--code", CODE, "--json"])
    data = json.loads(capsys.readouterr().out)
    ro = data["rain_outlook"]
    assert ro["window_hours"] == 48 and ro["will_rain"] is True and "slots" not in ro
    assert [e["starts"] for e in ro["episodes"]] == ["2026-11-11 16:00:00", "2026-11-12 01:00:00"]
    assert data["next_forecast"]["weather_desc_en"] == "Mostly Cloudy"     # existing keys unchanged


def test_full_json_has_rain_outlook_over_72h(user_cli, capsys):
    b.main(["--code", CODE, "--full", "--json"])
    data = json.loads(capsys.readouterr().out)
    assert data["rain_outlook"]["window_hours"] == 72 and len(data["forecasts"]) == len(USER_SLOTS_RAW)


def test_default_view_shows_covering_warning_first(live_alerts, monkeypatch, db, capsys):
    routed(monkeypatch, db, UBUD_STORM)
    b.main(["--code", CODE])
    out = capsys.readouterr().out
    assert "BMKG warning: Thunderstorm This Afternoon: active since 13:00" in out
    assert out.index("BMKG warning") < out.index("RAIN OUTLOOK") < out.index("NEXT UPCOMING FORECAST")


def test_default_view_no_alerts_flag_and_flaky_feed(live_alerts, monkeypatch, db, capsys):
    feed_calls = routed(monkeypatch, db, UBUD_STORM)
    b.main(["--code", CODE, "--no-alerts"])
    assert feed_calls == [] and "BMKG warning" not in capsys.readouterr().out
    routed(monkeypatch, db, feed_error=requests.exceptions.ConnectionError("down"))
    assert b.main(["--code", CODE, "--refresh"]) == 0
    out, err = capsys.readouterr()
    assert "RAIN OUTLOOK" in out and "BMKG warning" not in out and err == ""
    b.main(["--code", CODE, "--json"])
    assert "warnings" not in json.loads(capsys.readouterr().out)


def test_default_json_warnings_key_when_feed_ok(live_alerts, monkeypatch, db, capsys):
    routed(monkeypatch, db, UBUD_STORM)
    b.main(["--code", CODE, "--json"])
    assert len(json.loads(capsys.readouterr().out)["warnings"]) == 1


if __name__ == "__main__":  # allow `python test_cuaca.py`
    sys.exit(pytest.main([__file__, "-q"]))
