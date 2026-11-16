"""One Gmail sync pass against a stand-in Gmail built from made-up e-mails (no HTTP, no keychain)."""

from contextlib import closing
from datetime import UTC, date, datetime

import pytest
from helpers import add_job, one
from test_tracker import version

from app import db, tracker
from app.config import AIRole
from app.gmail import apply, model, sync
from app.gmail.client import GmailError, Gone, HistoryTooOld

NOW = datetime(2026, 11, 4, 18, 0, tzinfo=UTC)


def email(
    message_id, sender, subject, snippet="", thread=None, received="2026-11-04T10:00:00+00:00", labels=("INBOX",)
):
    return {"id": message_id, "thread_id": thread or f"t-{message_id}", "received_on": received, "from": sender,
            "subject": subject, "snippet": snippet, "labels": list(labels)}  # fmt: skip


class FakeGmail:
    """Messages in a mailbox with a position that grows with each new one, like Gmail's history."""

    def __init__(self, *messages):
        self.messages, self.added, self.position = {}, [], 100
        self.queries, self.arrives_during_search, self.too_old, self.broken, self.bodies = [], None, False, set(), []
        self.gone, self.during_message, self.during_history = set(), None, None
        for message in messages:
            self.deliver(message)

    def deliver(self, message):
        self.position += 1
        self.messages[message["id"]] = message
        self.added.append((self.position, message["id"]))

    def profile(self):
        return "jordan@example.com", str(self.position)

    def search(self, query):
        self.queries.append(query)
        found = list(self.messages)
        if self.arrives_during_search:  # arrives after the search looked, before it answered
            self.deliver(self.arrives_during_search)
            self.arrives_during_search = None
        return found

    def history(self, start):
        if self.during_history:
            self.during_history()
        if self.too_old:
            raise HistoryTooOld("too old")
        return [message_id for position, message_id in self.added if position > int(start)], str(self.position)

    def body(self, message_id):
        if message_id in self.gone:
            raise Gone("gone")
        self.bodies.append(message_id)
        return self.messages[message_id].get("body", "")

    def message(self, message_id):
        if self.during_message:
            self.during_message(message_id)
        if message_id in self.gone:
            raise Gone("gone")
        if message_id in self.broken:
            raise GmailError("Gmail is busy; the next sync tries again.")
        return self.messages[message_id]


@pytest.fixture
def acme(conn):
    """A Ready card for Acme (a finished version, nothing moved yet)."""
    with conn:
        job = add_job(conn, "ML Intern", company="Acme")
        version(conn, job)
    return job


def row(conn, message_id):
    return one(conn, "SELECT label, job_id, moved, to_check, subject, candidates FROM emails WHERE message_id = ?",
               message_id)  # fmt: skip


def test_the_first_sync_reads_back_sorts_matches_and_keeps_only_what_needs_you(conn, acme):
    gmail = FakeGmail(
        email("m1", "Acme <no-reply@greenhouse.io>", "Thank you for applying to Acme"),
        email(
            "m2",
            "Initrode <jobs@initrode.example>",
            "Your application",
            "Unfortunately we will not be moving forward with your application.",
        ),
        email("m3", "Shop <news@shop.example>", "Our autumn sale"),
    )
    result = sync.run(conn, gmail, 60, NOW)
    assert result == "Read 3 new e-mails: 1 card moved, 1 to check."
    assert gmail.queries[0].startswith(
        "newer_than:60d -in:sent -in:drafts -in:spam -in:trash -in:chats {from:greenhouse.io "
    )
    assert tracker.stage_of(conn, acme) == "applied"
    assert row(conn, "m1") == ("confirmation", acme, 1, 0, None, "[]")
    assert row(conn, "m2") == ("rejection", None, 0, 1, "Your application", "[]")
    assert row(conn, "m3") is None  # a newsletter leaves nothing behind
    assert one(conn, "SELECT history_id, last_sync_on, last_result FROM gmail_sync") == ("103", NOW.isoformat(), result)


def test_the_next_sync_reads_only_new_e_mails_from_the_saved_position(conn, acme):
    gmail = FakeGmail(email("m1", "Acme <no-reply@greenhouse.io>", "Thank you for applying to Acme"))
    sync.run(conn, gmail, 60, NOW)
    gmail.deliver(email("m2", "Acme <no-reply@greenhouse.io>", "Acme: we would like to schedule an interview"))
    gmail.added.append((gmail.position, "m1"))  # Gmail reporting an old one again: skipped
    assert sync.run(conn, gmail, 60, NOW) == "Read 1 new e-mail: 1 card moved, 0 to check."
    assert len(gmail.queries) == 1 and tracker.stage_of(conn, acme) == "interview"
    assert one(conn, "SELECT history_id FROM gmail_sync")[0] == "102"


def test_a_reply_in_the_same_thread_is_about_the_same_job(conn, acme):
    gmail = FakeGmail(
        email("m1", "Acme <no-reply@greenhouse.io>", "Thank you for applying to Acme", thread="t1"),
        email("m2", "Sam <sam@gmail.example>", "Re: next week", "We would like to invite you to interview.", "t1",
              "2026-11-04T11:00:00+00:00"),
    )  # fmt: skip
    sync.run(conn, gmail, 60, NOW)
    assert row(conn, "m2")[:3] == ("interview", acme, 1) and tracker.stage_of(conn, acme) == "interview"


def test_the_company_writing_with_no_phrase_is_unclear_for_the_local_model(conn, acme):
    tracker.move(conn, acme, "ready", "applied", NOW.date())
    sync.run(
        conn, FakeGmail(email("m1", "Acme Team <team@acme.example>", "A quick note about your application")), 60, NOW
    )
    assert row(conn, "m1") == (
        "unclear",
        acme,
        0,
        1,
        "A quick note about your application",
        f"[{acme}]",
    )  # on the list until decided
    assert tracker.stage_of(conn, acme) == "applied"


def test_two_jobs_the_e_mail_could_be_are_kept_to_check_with_both(conn, acme):
    with conn:
        other = add_job(conn, "Robotics Intern", company="Acme")
        version(conn, other)
    sync.run(
        conn, FakeGmail(email("m1", "Acme <jobs@acme.example>", "Your application", "Thanks for applying")), 60, NOW
    )
    assert row(conn, "m1") == ("confirmation", None, 0, 1, "Your application", f"[{acme}, {other}]")


def test_a_history_gmail_no_longer_has_searches_from_the_last_sync(conn, acme):
    gmail = FakeGmail()
    sync.run(conn, gmail, 60, NOW)
    gmail.too_old = True
    gmail.deliver(email("m1", "Acme <no-reply@greenhouse.io>", "Thank you for applying to Acme"))
    sync.run(conn, gmail, 60, datetime(2026, 11, 20, tzinfo=UTC))
    assert gmail.queries[1].startswith("after:2026/11/03 -in:sent") and tracker.stage_of(conn, acme) == "applied"
    assert one(conn, "SELECT history_id FROM gmail_sync")[0] == "101"


def test_an_e_mail_arriving_during_the_first_search_is_read_next_time(conn, acme):
    gmail = FakeGmail()
    gmail.arrives_during_search = email("late", "Acme <no-reply@greenhouse.io>", "Thank you for applying to Acme")
    sync.run(conn, gmail, 60, NOW)
    sync.run(conn, gmail, 60, NOW)
    assert row(conn, "late")[0] == "confirmation" and tracker.stage_of(conn, acme) == "applied"


def test_a_gmail_error_half_way_keeps_what_was_done_and_the_old_position(conn, acme):
    gmail = FakeGmail(
        email("m1", "Acme <no-reply@greenhouse.io>", "Thank you for applying to Acme"),
        email("m2", "Acme <no-reply@greenhouse.io>", "Acme: schedule an interview"),
    )
    gmail.broken.add("m2")
    with pytest.raises(GmailError, match="busy"):
        sync.run(conn, gmail, 60, NOW)
    assert one(conn, "SELECT history_id, last_sync_on, last_result FROM gmail_sync") == (
        None, None, "Gmail is busy; the next sync tries again."
    )  # fmt: skip
    assert row(conn, "m1")[0] == "confirmation" and row(conn, "m2") is None


def test_the_same_sync_twice_reads_nothing_again(conn, acme):
    gmail = FakeGmail(email("m1", "Acme <no-reply@greenhouse.io>", "Thank you for applying to Acme"))
    sync.run(conn, gmail, 60, NOW)
    with conn:
        conn.execute("UPDATE gmail_sync SET history_id = NULL")  # e.g. Disconnect and Connect again: a fresh search
    assert sync.run(conn, gmail, 60, NOW) == "Read 0 new e-mails: 0 cards moved, 0 to check."
    assert one(conn, "SELECT count(*) FROM emails")[0] == 1 and len(tracker.history(conn, acme)) == 1


LOCAL = AIRole(model="gemma4:26b-a4b-it-q8_0")
CLOUD = AIRole(service="anthropic", model="claude-sonnet-5-5", key_name="anthropic")
PRIVATE_TEXT = "Dear Jordan, your made-up interview code is 4321"


@pytest.fixture
def answers(monkeypatch):
    """The local model's answer for each e-mail it is asked about (by subject); records each question."""
    found = {"asked": []}

    def fake(role, subject, snippet, body):
        found["asked"].append(subject)
        return found.get(subject)

    monkeypatch.setattr(model, "label", fake)
    return found


def unclear_mailbox():
    return FakeGmail(
        email("m1", "Acme Team <team@acme.example>", "A quick note about your application")
        | {"body": PRIVATE_TEXT},  # Acme's card
        email("m2", "Jobs <no-reply@greenhouse.io>", "An update") | {"body": PRIVATE_TEXT},  # no card named
    )


def test_the_local_model_sorts_an_unclear_e_mail_with_its_card_off_the_list(conn, acme, answers):
    answers["A quick note about your application"] = "interview"
    result = sync.run(conn, unclear_mailbox(), 60, NOW, LOCAL)
    assert row(conn, "m1") == ("interview", acme, 1, 0, None, "[]") and tracker.stage_of(conn, acme) == "interview"
    assert one(conn, "SELECT labelled_by FROM emails WHERE message_id = 'm1'")[0] == "local model"
    assert result.endswith(", 1 sorted by the local model.")


def test_other_takes_it_off_the_list_without_a_move(conn, acme, answers):
    answers["A quick note about your application"] = "other"
    sync.run(conn, unclear_mailbox(), 60, NOW, LOCAL)
    assert row(conn, "m1") == ("other", acme, 0, 0, None, "[]") and tracker.stage_of(conn, acme) is None


def test_an_e_mail_with_no_card_keeps_waiting_for_you_with_its_new_label(conn, acme, answers):
    answers["An update"] = "rejection"
    sync.run(conn, unclear_mailbox(), 60, NOW, LOCAL)
    assert row(conn, "m2") == ("rejection", None, 0, 1, "An update", "[]")
    assert row(conn, "m1")[0] == "unclear"  # no answer for it: it stays unclear


@pytest.mark.parametrize("role, scoring", [(LOCAL, True), (None, False), (CLOUD, False)])
def test_the_model_waits_while_scoring_runs_or_when_none_is_set(conn, acme, answers, role, scoring):
    answers["A quick note about your application"] = "interview"
    gmail = unclear_mailbox()
    sync.run(conn, gmail, 60, NOW, role, lambda: scoring)
    assert not answers["asked"] and not gmail.bodies and row(conn, "m1")[0] == "unclear"


def test_at_most_a_batch_of_e_mails_is_sorted_per_pass_newest_first(conn, acme, answers):
    gmail = FakeGmail(*(
        email(f"m{n}", "Jobs <no-reply@greenhouse.io>", f"Update {n}", received=f"2026-11-04T10:{n:02}:00+00:00")
        for n in range(25)
    ))  # fmt: skip
    sync.run(conn, gmail, 60, NOW, LOCAL)
    assert answers["asked"] == [f"Update {n}" for n in range(24, 4, -1)]


def test_an_e_mail_s_text_is_never_saved(conn, acme, answers):
    answers["A quick note about your application"] = "interview"
    gmail = unclear_mailbox()
    sync.run(conn, gmail, 60, NOW, LOCAL)
    assert gmail.bodies  # it was read for the model
    saved = " ".join(str(value) for found in conn.execute("SELECT * FROM emails") for value in found)
    assert "Jordan" not in saved and "4321" not in saved


def test_an_e_mail_gone_from_gmail_is_skipped_and_the_pass_carries_on(conn, acme):
    gmail = FakeGmail(
        email("draft", "Me <me@gmail.example>", "Re: interview"),
        email("m1", "Acme <no-reply@greenhouse.io>", "Thank you for applying to Acme"),
    )
    gmail.gone.add("draft")
    assert sync.run(conn, gmail, 60, NOW) == "Read 1 new e-mail: 1 card moved, 0 to check."
    assert row(conn, "draft") is None and one(conn, "SELECT history_id FROM gmail_sync")[0] == "102"


def test_failed_passes_never_move_the_restart_point(conn, acme):
    gmail = FakeGmail()
    sync.run(conn, gmail, 60, NOW)  # a good pass on 4 Nov
    gmail.broken.add("m1")
    gmail.deliver(email("m1", "Acme <no-reply@greenhouse.io>", "Thank you for applying to Acme"))
    for day in (10, 15, 24):  # the sign-in or Gmail fails for weeks
        with pytest.raises(GmailError):
            sync.run(conn, gmail, 60, datetime(2026, 11, day, tzinfo=UTC))
    assert one(conn, "SELECT last_sync_on FROM gmail_sync")[0] == NOW.isoformat()
    gmail.broken.clear()
    gmail.too_old = True
    sync.run(conn, gmail, 60, datetime(2026, 11, 25, tzinfo=UTC))
    assert gmail.queries[-1].startswith("after:2026/11/03 ") and tracker.stage_of(conn, acme) == "applied"


@pytest.mark.parametrize("label", ["SENT", "DRAFT", "SPAM", "TRASH", "CHAT"])
def test_your_own_mail_drafts_spam_bin_and_chats_are_never_read(conn, acme, label):
    gmail = FakeGmail(email("m1", "Acme <no-reply@greenhouse.io>", "Thank you for applying to Acme", thread="t1"))
    sync.run(conn, gmail, 60, NOW)
    gmail.deliver(email("mine", "Me <me@gmail.example>", "Re: Acme", "Unfortunately I can't make Tuesday.", "t1",
                        labels=("INBOX", label)))  # fmt: skip
    sync.run(conn, gmail, 60, NOW)
    assert row(conn, "mine") is None and tracker.stage_of(conn, acme) == "applied"


def test_a_company_s_ordinary_mail_leaves_nothing_behind_but_its_job_mail_is_looked_at(conn, acme):
    tracker.move(conn, acme, "ready", "applied", NOW.date())
    gmail = FakeGmail(
        email("shop", "Acme Store <orders@acme.example>", "Your package has shipped"),
        email("news", "Shop <news@shop.example>", "Our autumn sale"),
        email("job", "Acme Team <team@acme.example>", "About your interview"),
    )
    sync.run(conn, gmail, 60, NOW)
    assert row(conn, "shop") is None and row(conn, "news") is None
    assert row(conn, "job")[0] == "unclear"
    assert one(conn, "SELECT count(*) FROM emails")[0] == 1


def test_read_all_sorts_every_e_mail_and_searches_without_job_signs(conn, acme):
    tracker.move(conn, acme, "ready", "applied", NOW.date())
    gmail = FakeGmail(
        email("chat", "Acme Team <team@acme.example>", "Quick chat?", "Are you free on Tuesday?"),
        email("news", "Shop <news@shop.example>", "Our autumn sale"),
    )
    assert sync.run(conn, gmail, 60, NOW, read_all=True) == "Read 2 new e-mails: 0 cards moved, 1 to check."
    assert gmail.queries == ["newer_than:60d -in:sent -in:drafts -in:spam -in:trash -in:chats"]
    assert row(conn, "chat")[:2] == ("unclear", acme) and row(conn, "news") is None


def test_read_all_never_moves_a_card_on_mail_with_no_job_sign(conn, acme):
    tracker.move(conn, acme, "ready", "applied", NOW.date())
    gmail = FakeGmail(email("webinar", "Acme <news@acme.example>", "Confirm your availability for our webinar"))
    assert sync.run(conn, gmail, 60, NOW, read_all=True) == "Read 1 new e-mail: 0 cards moved, 1 to check."
    assert tracker.stage_of(conn, acme) == "applied" and row(conn, "webinar")[:4] == ("unclear", acme, 0, 1)


def test_a_chosen_period_is_read_once_and_leaves_the_regular_sync_where_it_was(conn, acme):
    gmail = FakeGmail(email("m1", "Acme <no-reply@greenhouse.io>", "Thank you for applying to Acme"))
    result = sync.period(conn, gmail, date(2026, 10, 1), date(2026, 10, 31))
    assert result == "Read 1 new e-mail from 2026-10-01 to 2026-10-31: 1 card moved, 0 to check."
    assert gmail.queries[0].startswith("after:2026/10/01 before:2026/11/01 -in:sent -in:drafts")
    assert "{from:greenhouse.io " in gmail.queries[0] and tracker.stage_of(conn, acme) == "applied"
    assert one(conn, "SELECT count(*) FROM gmail_sync")[0] == 0  # nothing of the regular sync's is saved
    assert sync.period(conn, gmail, date(2026, 10, 1), date(2026, 10, 31)).startswith("Read 0 new e-mails")


def test_a_period_with_more_than_one_search_reads_says_so(conn, monkeypatch):
    monkeypatch.setattr(sync, "SEARCH_LIMIT", 1)
    gmail = FakeGmail(email("news", "Shop <news@shop.example>", "Our autumn sale"))
    result = sync.period(conn, gmail, date(2026, 10, 1), date(2026, 10, 31), read_all=True)
    assert result.endswith("choose a period that ends earlier.") and not sync.failed(result)


def test_a_model_that_can_t_answer_stops_the_batch_after_one_try(conn, acme, monkeypatch):
    def off(*_):
        raise model.Unavailable

    monkeypatch.setattr(model, "label", off)
    gmail = FakeGmail(*(email(f"m{n}", "Jobs <no-reply@greenhouse.io>", f"Update {n}") for n in range(5)))
    sync.run(conn, gmail, 60, NOW, LOCAL)
    assert len(gmail.bodies) == 1 and one(conn, "SELECT count(*) FROM emails WHERE label = 'unclear'")[0] == 5


def test_scoring_is_checked_before_each_e_mail_the_model_reads(conn, acme, answers):
    gmail = FakeGmail(*(email(f"m{n}", "Jobs <no-reply@greenhouse.io>", f"Update {n}") for n in range(5)))
    checks = iter([False, False, True])  # a scoring run starts after the second e-mail
    sync.run(conn, gmail, 60, NOW, LOCAL, lambda: next(checks))
    assert len(answers["asked"]) == 2


def test_an_unclear_e_mail_gone_from_gmail_leaves_the_list_and_is_never_fetched_again(conn, acme, answers):
    gmail = unclear_mailbox()
    sync.run(conn, gmail, 60, NOW)
    gmail.gone.add("m1")
    answers["An update"] = "rejection"
    assert sync.run(conn, gmail, 60, NOW, LOCAL).endswith("1 sorted by the local model.")
    assert row(conn, "m1") == ("unclear", acme, 0, 0, None, "[]")
    asked = len(answers["asked"])
    sync.run(conn, gmail, 60, NOW, LOCAL)
    assert len(answers["asked"]) == asked  # not asked about again


def test_your_decision_while_the_model_reads_wins(conn, acme, monkeypatch):
    sync.run(conn, unclear_mailbox(), 60, NOW)

    def slow(role, subject, snippet, body):  # you decide on m1 while the model is still reading it
        if subject == "A quick note about your application":
            apply.decide(conn, "m1", acme, "rejection")
        return "interview"

    monkeypatch.setattr(model, "label", slow)
    sync.run(conn, unclear_mailbox(), 60, NOW, LOCAL)
    assert one(conn, "SELECT label, labelled_by FROM emails WHERE message_id = 'm1'") == ("rejection", "you")
    assert tracker.stage_of(conn, acme) == "rejected"


@pytest.mark.parametrize("stage, kept", [("applied", ("confirmation", 0)), ("interview", ("unclear", 1))])
def test_thank_you_for_applying_is_quiet_in_applied_and_looked_at_past_it(conn, acme, stage, kept):
    tracker.move(conn, acme, "ready", stage, NOW.date())
    sync.run(conn, FakeGmail(email("m1", "Acme <no-reply@greenhouse.io>", "Thank you for applying to Acme")), 60, NOW)
    assert (row(conn, "m1")[0], row(conn, "m1")[3]) == kept and tracker.stage_of(conn, acme) == stage


def test_a_shop_s_unfortunately_about_no_job_leaves_nothing(conn, acme):
    sync.run(
        conn,
        FakeGmail(email("m1", "Shop <news@shop.example>", "Delivery", "Unfortunately your parcel is late.")),
        60,
        NOW,
    )
    assert row(conn, "m1") is None


@pytest.mark.parametrize(
    "sender, subject, snippet",
    [("Payroll <pay@payroll.example>", "Your take-home pay for October", ""),
     ("Clinic <hello@clinic.example>", "Visit", "Please confirm your availability for your visit."),
     ("Fixit <shop@fixit.example>", "Ready for pickup", "Your phone screen repair is ready."),
     ("Acme Store <orders@acme.example>", "Your order", "Unfortunately your package is delayed."),
     ("Acme Store <deals@acme.example>", "Today's offer: 30% off headphones", "")],
)  # fmt: skip
def test_mail_with_no_job_signal_leaves_nothing_whatever_its_words(conn, acme, sender, subject, snippet):
    tracker.move(conn, acme, "ready", "applied", NOW.date())
    sync.run(conn, FakeGmail(email("m1", sender, subject, snippet)), 60, NOW)
    assert row(conn, "m1") is None


def test_job_mail_from_a_company_with_two_cards_waits_for_you_with_both(conn, acme):
    with conn:
        other = add_job(conn, "Robotics Intern", company="Acme")
        version(conn, other)
    sync.run(conn, FakeGmail(email("m1", "Acme Team <team@acme.example>", "About your interview next week")), 60, NOW)
    assert row(conn, "m1") == ("unclear", None, 0, 1, "About your interview next week", f"[{acme}, {other}]")


def test_a_stranger_s_mail_about_no_card_needs_a_job_word_in_its_subject(conn, acme):
    gmail = FakeGmail(
        email("mum", "Mum <mum@family.example>", "Sunday call", "Dad says the offer letter finally came through!"),
        email("agency", "Priya <priya@talentbridge.example>", "Exciting Data Engineer role", "Open to a phone screen?"),
    )
    sync.run(conn, gmail, 60, NOW)
    assert row(conn, "mum") is None and row(conn, "agency")[:4] == ("interview", None, 0, 1)


# Disconnect while a pass runs: done through a second connection, as the dashboard's route does

SIGNED_IN = "2026-11-01T09:00:00+00:00"


def signed_in(conn):
    with conn:
        conn.execute("INSERT OR IGNORE INTO gmail_sync (id) VALUES (1)")
        conn.execute("UPDATE gmail_sync SET connected_on = ? WHERE id = 1", (SIGNED_IN,))


def disconnect(data_dir, to=None):
    """What Settings → Gmail → Disconnect does (or a new connect, with `to`), on its own connection."""
    with closing(db.connect(data_dir)) as other, other:
        other.execute("UPDATE gmail_sync SET connected_on = ?, history_id = NULL WHERE id = 1", (to,))


def three_mails():
    return FakeGmail(
        email("m1", "Acme <no-reply@greenhouse.io>", "Thank you for applying to Acme"),
        email("m2", "Acme <no-reply@greenhouse.io>", "Acme: we would like to schedule an interview"),
        email("m3", "Initrode <jobs@initrode.example>", "Your application", "Unfortunately, not moving forward."),
    )


@pytest.mark.parametrize("to", [None, "2026-11-04T09:00:00+00:00"])  # Disconnect, or a connect to another account
def test_a_pass_stops_when_disconnect_comes_during_an_e_mail_s_download_and_that_e_mail_is_dropped(
    conn, data_dir, acme, to
):
    signed_in(conn)
    gmail = three_mails()
    gmail.during_message = lambda message_id: message_id == "m2" and disconnect(data_dir, to)
    with pytest.raises(GmailError, match="Gmail was disconnected, so this check stopped."):
        sync.run(conn, gmail, 60, NOW)
    assert row(conn, "m1")[0] == "confirmation" and row(conn, "m2") is None and row(conn, "m3") is None
    saved = one(conn, "SELECT history_id, last_sync_on, last_result FROM gmail_sync")
    assert saved == (None, None, "Gmail was disconnected, so this check stopped.")  # nothing of an e-mail in it


def test_a_pass_that_needs_no_gmail_call_after_disconnect_cannot_write_its_old_position_back(conn, data_dir, acme):
    signed_in(conn)
    gmail = FakeGmail(email("m1", "Acme <no-reply@greenhouse.io>", "Thank you for applying to Acme"))
    sync.run(conn, gmail, 60, NOW)
    assert one(conn, "SELECT history_id FROM gmail_sync")[0] == "101"
    gmail.during_history = lambda: disconnect(data_dir)  # nothing new to read after it: only the position is left
    with pytest.raises(GmailError, match="disconnected"):
        sync.run(conn, gmail, 60, NOW)
    assert one(conn, "SELECT history_id, last_sync_on FROM gmail_sync") == (None, NOW.isoformat())  # the old time stays


@pytest.mark.parametrize("began", [None, "2026-10-01T09:00:00+00:00"])  # disconnected, or another account's sign-in
def test_a_pass_whose_sign_in_was_read_for_another_connection_asks_gmail_nothing(conn, acme, began):
    signed_in(conn)
    gmail = three_mails()
    for call in (
        lambda: sync.run(conn, gmail, 60, NOW, connected_on=began),
        lambda: sync.period(conn, gmail, date(2026, 11, 1), date(2026, 11, 4), connected_on=began),
    ):
        with pytest.raises(GmailError, match="Gmail was disconnected, so this check stopped."):
            call()
    assert gmail.queries == [] and one(conn, "SELECT count(*) FROM emails")[0] == 0  # Gmail was asked nothing
    assert one(conn, "SELECT history_id, last_sync_on FROM gmail_sync") == (None, None)
    assert sync.run(conn, three_mails(), 60, NOW, connected_on=sync.connected(conn)).startswith("Read 3 new e-mails")


def test_a_chosen_period_stops_the_same_way(conn, data_dir, acme):
    signed_in(conn)
    gmail = three_mails()
    gmail.during_message = lambda message_id: message_id == "m2" and disconnect(data_dir)
    with pytest.raises(GmailError, match="disconnected"):
        sync.period(conn, gmail, date(2026, 11, 1), date(2026, 11, 4))
    assert row(conn, "m1") is not None and row(conn, "m2") is None


def test_the_local_model_stops_and_saves_nothing_after_disconnect(conn, data_dir, acme, answers):
    signed_in(conn)
    answers["A quick note about your application"] = "interview"
    gmail, calls = unclear_mailbox(), []

    def second_look(message_id):  # the first look is the read; the second is the model's
        calls.append(message_id)
        if calls.count("m1") == 2:
            disconnect(data_dir)

    gmail.during_message = second_look
    with pytest.raises(GmailError, match="disconnected"):
        sync.run(conn, gmail, 60, NOW, LOCAL)
    assert row(conn, "m1") == ("unclear", acme, 0, 1, "A quick note about your application", f"[{acme}]")  # not sorted
    assert tracker.stage_of(conn, acme) is None


def test_a_pass_with_the_same_sign_in_all_through_saves_its_position_as_before(conn, acme):
    signed_in(conn)
    result = sync.run(conn, three_mails(), 60, NOW)
    assert one(conn, "SELECT history_id, last_result FROM gmail_sync") == ("103", result)


def test_a_pass_cut_off_between_two_e_mails_does_not_download_the_next(conn, data_dir, acme, monkeypatch):
    signed_in(conn)
    gmail, asked = three_mails(), []
    gmail.during_message = asked.append
    real = sync._one

    def one_then_disconnect(*args):
        found = real(*args)
        disconnect(data_dir)  # during the work on the first e-mail, after its download
        return found

    monkeypatch.setattr(sync, "_one", one_then_disconnect)
    with pytest.raises(GmailError, match="disconnected"):
        sync.run(conn, gmail, 60, NOW)
    assert asked == ["m1"]  # the second was never fetched
