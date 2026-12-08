"""Kioku's sync server against Anki's own, request by request.

Three devices make random changes (notes, reviews, decks, options, tags,
media, a schema change now and then) and sync in random order. A proxy
sends every request to both servers and records any difference in their
answers. At the end both servers must hold the same collection, and every
device must hold exactly what the server holds.

Two limits of Anki's protocol are kept out of the way, because both
servers share them: when two devices change the same object within the same
second neither copy is newer and each side keeps its own, so a device waits
for the clock to tick before taking over from another; and two devices that
create decks with the same name end up with "Name" and "Name+", which the
first device never hears about, so deck names include the device's name.
"""

from __future__ import annotations

import os
import random
import time

import pytest

from .sync_support import (
    Device,
    KiokuHub,
    RustHub,
    TeeProxy,
    make_seed,
    media_files,
    snapshot,
    snapshot_diff,
)

TAGS = ["alpha", "beta", "Gamma", "lang::fr", "Lang::de", "x::y::z"]


def _decks(col):
    return [d for d in col.decks.all_names_and_ids() if not col.decks.is_filtered(d.id)]


def add_note(col, rng):
    kind = rng.choice(["Basic", "Basic", "Basic (and reversed card)", "Cloze"])
    note = col.new_note(col.models.by_name(kind))
    if kind == "Cloze":
        note.fields[0] = f"{{{{c1::word {rng.randint(0, 999)}}}}} and {{{{c2::other}}}}"
    else:
        note.fields[0] = f"question {rng.random():.6f}"
        note.fields[1] = f"answer <b>{rng.randint(0, 99)}</b>"
    note.tags = rng.sample(TAGS, rng.randint(0, 2))
    col.add_note(note, rng.choice(_decks(col)).id)


def edit_note(col, rng):
    nids = col.find_notes("")
    if nids:
        note = col.get_note(rng.choice(nids))
        note.fields[0] += f" edit{rng.randint(0, 9)}"
        if rng.random() < 0.5:
            note.tags = sorted(set(note.tags) ^ {rng.choice(TAGS)})
        col.update_note(note)


def delete_note(col, rng):
    nids = col.find_notes("")
    if len(nids) > 4:
        col.remove_notes([rng.choice(nids)])


def review(col, rng):
    for _ in range(rng.randint(1, 5)):
        card = col.sched.getCard()
        if card is None:
            return
        card.start_timer()
        col.sched.answerCard(card, rng.randint(1, 4))


def add_deck(col, rng):
    col.decks.id(f"Deck {col.kioku_device} {rng.randint(0, 3)}::Part {rng.randint(0, 2)}")


def rename_deck(col, rng):
    decks = [d for d in _decks(col) if d.id != 1]
    if decks:
        deck = col.decks.get(rng.choice(decks).id)
        deck["name"] = deck["name"] + "'"
        col.decks.save(deck)


def delete_deck(col, rng):
    decks = [d for d in _decks(col) if d.id != 1]
    if decks:
        col.decks.remove([rng.choice(decks).id])


def move_cards(col, rng):
    cids = col.find_cards("")
    if cids:
        col.set_deck(rng.sample(cids, min(len(cids), 3)), rng.choice(_decks(col)).id)


def deck_options(col, rng):
    conf = col.decks.config_dict_for_deck_id(1)
    conf["new"]["perDay"] = rng.randint(5, 50)
    col.decks.save(conf)


def new_preset(col, rng):
    conf = col.decks.add_config_returning_id(f"Preset {rng.randint(0, 3)}")
    deck = col.decks.get(rng.choice(_decks(col)).id)
    deck["conf"] = conf
    col.decks.save(deck)


def card_actions(col, rng):
    cids = col.find_cards("")
    if not cids:
        return
    cid = rng.choice(cids)
    action = rng.randint(0, 4)
    if action == 0:
        col.sched.suspend_cards([cid])
    elif action == 1:
        col.sched.unsuspend_cards([cid])
    elif action == 2:
        col.sched.bury_cards([cid])
    elif action == 3:
        col.sched.set_due_date([cid], str(rng.randint(0, 9)))
    else:
        col.set_user_flag_for_cards(rng.randint(0, 7), [cid])


def tags(col, rng):
    nids = col.find_notes("")
    if nids:
        col.tags.bulk_add(rng.sample(nids, min(2, len(nids))), rng.choice(TAGS) + "::sub")


def add_media(col, rng):
    name = col.media.write_data(f"pic{rng.randint(0, 6)}.png", rng.randbytes(rng.randint(1, 3000)))
    nids = col.find_notes("")
    if nids:
        note = col.get_note(rng.choice(nids))
        note.fields[-1] += f'<img src="{name}">'
        col.update_note(note)


def delete_media(col, rng):
    folder = col.media.dir()
    files = sorted(f for f in os.listdir(folder) if not f.startswith("."))
    if files:
        os.remove(os.path.join(folder, rng.choice(files)))


def settings(col, rng):
    col.set_config(f"test.setting{rng.randint(0, 2)}", rng.randint(0, 100))


def note_type_style(col, rng):
    nt = col.models.by_name("Basic")
    nt["css"] += f"\n/* {rng.randint(0, 999)} */"
    col.models.update_dict(nt)


def schema_change(col, rng):
    nt = col.models.by_name("Basic (and reversed card)")
    col.models.add_field(nt, col.models.new_field(f"Extra {rng.randint(0, 999)}"))
    col.models.update_dict(nt)


OPERATIONS = [
    (add_note, 8),
    (edit_note, 6),
    (delete_note, 2),
    (review, 6),
    (add_deck, 2),
    (rename_deck, 1),
    (delete_deck, 1),
    (move_cards, 2),
    (deck_options, 1),
    (new_preset, 1),
    (card_actions, 3),
    (tags, 2),
    (add_media, 2),
    (delete_media, 1),
    (settings, 1),
    (note_type_style, 1),
    (schema_change, 0.3),
]


@pytest.mark.parametrize("seed", [1, 2])
def test_kioku_answers_like_ankis_own_server(tmp_path, seed):
    rng = random.Random(seed)
    seed_file = make_seed(tmp_path / "seed.anki2")
    kioku = KiokuHub(tmp_path / "kioku", seed=seed_file)
    rust = RustHub(tmp_path / "anki", seed=seed_file)
    tee = TeeProxy(kioku.url, rust.url, (RustHub.USER, RustHub.PASSWORD), tmp_path)
    devices = [Device(tmp_path / f"device{i}", tee.url, name=f"device {i}") for i in range(3)]
    try:
        for i, device in enumerate(devices):
            device.login()
            assert device.sync() == "FULL_DOWNLOAD:download"
            device.col.kioku_device = i  # type: ignore[attr-defined]

        ops, weights = zip(*OPERATIONS)
        log = []
        last = (None, 0)
        for _step in range(40):
            device = rng.choice(devices)
            if last[0] is not device:
                while int(time.time()) == last[1]:
                    time.sleep(0.02)
            for op in rng.choices(ops, weights, k=rng.randint(1, 3)):
                op(device.col, rng)
                log.append(f"{device.name}: {op.__name__}")
            last = (device, int(time.time()))
            log.append(f"{device.name}: sync {device.sync(prefer=rng.choice(['upload', 'download']))}")
            assert not tee.differences, "\n".join(log[-12:] + tee.differences)

        for _ in range(2):
            for device in devices:
                log.append(f"{device.name}: sync {device.sync(prefer='download')}")
        assert not tee.differences, "\n".join(tee.differences)

        with kioku.store.col() as col:
            server = snapshot(col)
        for device in devices:
            assert snapshot(device.col) == server, device.name + "\n" + snapshot_diff(snapshot(device.col), server) + "\n" + "\n".join(log)
            assert media_files(device.path.with_name("collection.media")) == media_files(kioku.media_folder())
    finally:
        for device in devices:
            device.close()
        tee.stop()
        kioku.stop()
        rust.stop()

    # Both servers end with the same collection and the same files.
    assert snapshot(kioku.path) == snapshot(rust.path)
    assert media_files(kioku.media_folder()) == media_files(rust.media_folder())
