"""The welcome screens: login, the anti-forgery check, where /welcome opens, saving one screen at a time without
touching the others, a refused screen, how far you went and the last screen leading on into the setup, and merge,
missing and first_open on their own."""

import re
from contextlib import closing

import pytest
from helpers import csrf, log_in, post

from app import db, questionnaire
from app.web import welcome

DONE = {
    "contact.full_name": "Alex Example", "contact.email": "alex@example.com", "contact.phone": "+1 555 010 0000",
    "contact.city": "Springfield", "contact.country": "United States", "work.authorized_us": "yes",
    "work.sponsorship_now": "no", "work.sponsorship_future": "no",
}  # fmt: skip
FIELD = re.compile(r'name="((?:contact|work|availability|salary|education|eeo|other)\.\w+)"')


@pytest.fixture
def client(client):
    log_in(client)
    return client


def store(data_dir, **fields):
    with closing(db.connect(data_dir)) as conn:
        questionnaire.save(conn, questionnaire.check(questionnaire.typed(fields)))


def saved(data_dir):
    with closing(db.connect(data_dir)) as conn:
        return questionnaire.load(conn)[0]


def rows(data_dir):
    with closing(db.connect(data_dir)) as conn:
        return conn.execute("SELECT count(*) FROM questionnaire").fetchone()[0]


def screen(client, step, go="next", **fields):
    return post(client, f"/welcome/{step}", go=go, **fields)


def test_the_screens_need_a_login_and_the_pages_token(client, data_dir):
    answer = client.post("/welcome/1", data={"contact.full_name": "Alex Example", "csrf_token": "wrong"})
    assert answer.status_code == 403 and rows(data_dir) == 0
    client.post("/logout", data={"csrf_token": csrf(client)})
    for address in ("/welcome", "/welcome/1"):
        assert client.get(address, follow_redirects=False).headers["location"] == "/login"


def log_in_again(client):
    client.post("/logout", data={"csrf_token": csrf(client)})
    return log_in(client).headers["location"]


def opens(client):
    return client.get("/welcome", follow_redirects=False).headers["location"]


def finish(client):
    return post(client, "/setup/done", go="next")


def test_the_login_leads_to_the_setup_until_its_done_step_is_finished(client, data_dir):
    assert log_in_again(client) == "/welcome/1"
    store(data_dir, **DONE)
    assert log_in_again(client) == "/welcome/1"  # a database from before the mark
    assert screen(client, 6).headers["location"] == "/setup/resume"  # the last screen's Next does not finish
    assert log_in_again(client) == "/setup/resume"
    assert finish(client).headers["location"] == "/summary"
    assert log_in_again(client) == "/summary"
    assert "setup is not finished" not in client.get("/summary").text


def test_a_login_opens_the_screen_after_the_last_next_and_finish_later_keeps_it(client, data_dir):
    for step in (1, 2, 3):
        screen(client, step)
    assert log_in_again(client) == "/welcome/4"  # the browser was closed at screen 4
    assert screen(client, 4, "later").headers["location"] == "/summary"
    assert log_in_again(client) == "/welcome/4"
    screen(client, 4, "back")
    assert log_in_again(client) == "/welcome/4"
    text = client.get("/summary").text
    assert '<p class="hint">Your setup is not finished: <a href="/welcome/4">continue</a></p>' in text


def test_an_older_tab_never_moves_the_mark_back_nor_unfinishes(client, data_dir):
    screen(client, 5)
    screen(client, 2)  # an older tab
    assert log_in_again(client) == "/welcome/6"
    finish(client)
    screen(client, 3)  # an older tab, after the finish
    assert log_in_again(client) == "/summary"


def test_the_summary_names_what_is_missing_until_it_is_saved(client, data_dir):
    text = client.get("/summary").text
    assert '<a href="/welcome/1">continue</a>' in text and "Still missing" not in text  # one line
    finish(client)
    text = client.get("/summary").text
    assert "Still missing from your welcome questions: full name, email, phone, city, country" in text
    assert 'href="/welcome">Continue the welcome questions' in text and "setup is not finished" not in text
    store(data_dir, **{key: value for key, value in DONE.items() if key != "contact.phone"})
    assert "Still missing from your welcome questions: phone." in client.get("/summary").text
    store(data_dir, **DONE)
    assert "Still missing" not in client.get("/summary").text


def test_welcome_opens_the_first_screen_with_a_missing_answer_whatever_the_mark(client, data_dir):
    assert opens(client) == "/welcome/1"
    screen(client, 4)
    store(data_dir, **{key: value for key, value in DONE.items() if not key.startswith("work.")})
    assert opens(client) == "/welcome/3"
    finish(client)
    assert opens(client) == "/welcome/3"
    store(data_dir, **DONE)
    assert opens(client) == "/welcome/1"  # nothing missing: the first screen


@pytest.mark.parametrize("step", ["0", "7", "8", "07", "x", "-1"])
def test_an_unknown_step_goes_back_to_welcome_and_saves_nothing(client, data_dir, step):
    assert client.get(f"/welcome/{step}", follow_redirects=False).headers["location"] == "/welcome"
    assert screen(client, step, **{"contact.full_name": "Alex Example"}).headers["location"] == "/welcome"
    assert rows(data_dir) == 0


@pytest.mark.parametrize("number", range(1, len(welcome.SCREENS) + 1))
def test_each_screen_shows_exactly_its_fields(client, number):
    title, fields = welcome.SCREENS[number - 1]
    text = client.get(f"/welcome/{number}").text
    assert set(FIELD.findall(text)) == set(fields)
    assert f"Step 2 of 7: About you, screen {number} of {len(welcome.SCREENS)}" in text and f"<h2>{title}</h2>" in text
    assert ('value="back"' in text) == (number > 1) and 'value="next" class="primary">Next</button>' in text


def test_next_and_back_save_the_screen_and_the_questionnaire_page_shows_it(client, data_dir):
    assert screen(client, 1, **{"contact.full_name": "Alex Example"}).headers["location"] == "/welcome/2"
    assert screen(client, 2, "back", **{"contact.city": "Springfield"}).headers["location"] == "/welcome/1"
    contact = saved(data_dir)["contact"]
    assert (contact["full_name"], contact["city"]) == ("Alex Example", "Springfield")
    text = client.get("/questionnaire").text
    assert 'value="Alex Example"' in text and 'value="Springfield"' in text


def test_a_refused_screen_shows_the_message_at_its_field_and_saves_nothing(client, data_dir):
    answer = screen(client, 1, **{"contact.full_name": "Alex Example", "contact.phone": "12"})
    assert answer.status_code == 200 and rows(data_dir) == 0
    assert 'id="contact-phone" aria-invalid="true" aria-describedby="contact-phone-error"' in answer.text
    assert '<p class="error" id="contact-phone-error">Contact, phone: needs 7 to 15 digits' in answer.text
    assert 'value="Alex Example"' in answer.text and "screen 1 of 6" in answer.text
    assert 'role="alert">Not saved: Contact, phone: needs 7 to 15 digits' in answer.text and "Macro" not in answer.text


def test_a_screen_with_nothing_refused_says_nothing_about_saving(client):
    text = client.get("/welcome/1").text
    assert "Not saved" not in text and "Macro" not in text


def test_finish_later_saves_the_screen_then_goes_to_the_summary(client, data_dir):
    assert screen(client, 1, "later", **{"contact.full_name": "Alex Example"}).headers["location"] == "/summary"
    assert saved(data_dir)["contact"]["full_name"] == "Alex Example"
    answer = screen(client, 1, "later", **{"contact.phone": "12"})
    assert answer.status_code == 200 and 'id="contact-phone-error">Contact, phone: needs 7 to 15 digits' in answer.text
    assert saved(data_dir)["contact"]["phone"] == ""


def test_an_empty_box_keeps_its_answer_and_an_unticked_box_saves_false(client, data_dir):
    store(data_dir, **{"contact.city": "Springfield", "availability.remote": "1"})
    assert screen(client, 2, **{"contact.city": "", "availability.locations": "  "}).status_code == 303
    values = saved(data_dir)
    assert values["contact"]["city"] == "Springfield" and values["availability"]["remote"] is False


def test_an_old_tab_sent_twice_changes_only_its_own_screen(client, data_dir):
    store(data_dir, **DONE, **{"more.question.0": "Shoe size?", "more.answer.0": "9"})
    work = {"work.authorized_us": "no", "work.status": "", "work.sponsorship_now": "no", "work.sponsorship_future": ""}
    assert screen(client, 3, **work).headers["location"] == "/welcome/4"
    for _ in range(2):  # screen 1, opened before screen 3 changed, sent twice
        answer = screen(client, 1, **{"contact.full_name": "Sam Sample", "contact.email": ""})
        assert answer.headers["location"] == "/welcome/2"
    values = saved(data_dir)
    assert (values["contact"]["full_name"], values["contact"]["email"]) == ("Sam Sample", "alex@example.com")
    assert (values["work"]["authorized_us"], values["work"]["sponsorship_future"]) == ("no", "")
    assert [row["question"] for row in values["more"]] == ["Shoe size?"]


def test_the_last_screen_saves_and_leads_into_the_setup_twice_alike_without_finishing(client, data_dir):
    store(data_dir, **DONE)
    for _ in range(2):
        answer = screen(client, 6, **{"eeo.gender": questionnaire.NO_ANSWER})
        assert answer.headers["location"] == "/setup/resume"
    values = saved(data_dir)
    assert (values["contact"]["full_name"], values["eeo"]["gender"]) == ("Alex Example", questionnaire.NO_ANSWER)
    assert log_in_again(client) == "/setup/resume"
    with closing(db.connect(data_dir)) as conn:
        assert conn.execute("SELECT reached, finished_on FROM welcome").fetchone() == (6, None)


def test_merge_changes_only_the_screens_fields_as_sent():
    saved_values = questionnaire.Answers().model_dump(mode="json")
    saved_values["contact"] |= {"full_name": "Alex Example", "city": "Springfield"}
    saved_values["availability"] |= {"relocate": "yes", "remote": True}
    form = {"contact.full_name": "Sam Sample", "contact.city": " ", "contact.state": "IL", "availability.relocate": ""}
    merged = welcome.merge(saved_values, form, welcome.SCREENS[1][1])
    assert merged["contact"] == saved_values["contact"] | {"state": "IL"}  # the name is screen 1's; blank city kept
    availability = questionnaire.check(merged).availability
    assert (availability.relocate, availability.remote) == ("", False)
    assert saved_values["contact"]["state"] == ""  # the saved answers given are not changed


def test_missing_and_first_open():
    values = questionnaire.Answers().model_dump(mode="json")
    assert welcome.missing(values) == list(welcome.DONE) and welcome.first_open(values) == 0
    values["contact"] |= {"full_name": "Alex Example", "email": "alex@example.com", "phone": "+1 555 010 0000"}
    assert welcome.first_open(values) == 1
    values = questionnaire.check(questionnaire.typed(DONE)).model_dump(mode="json")
    assert welcome.missing(values) == [] and welcome.first_open(values) == 0


def test_a_refused_check_keeps_its_message_and_names_each_field():
    with pytest.raises(questionnaire.QuestionnaireError) as error:
        questionnaire.check({"contact": {"phone": "12"}, "salary": {"minimum": 5, "maximum": 1}})
    phone = "Contact, phone: needs 7 to 15 digits (spaces and + - ( ) . are fine)"
    order = "Salary: the minimum is above the maximum"
    assert str(error.value) == f"{phone}; {order}"
    assert error.value.fields == {"contact.phone": phone, "salary": order}
