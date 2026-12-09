# plinius-ai in Spanish: the fourth language the assistant speaks, next to German, English and French. Every
# template has its Spanish text (usted or tú, as Sie or du), the rules hear Spanish requests, and times, days,
# alarms and appointments are read and said the Spanish way. What the model and the phone do is faked as in
# test_desktop_plinius_ai.py.

import ast
import datetime

import pytest

from test_desktop_plinius_ai import SCRIPT, TODAY, Rnd, ai, cal, calls, dialog  # noqa: F401 (fixtures)

NOW = datetime.datetime(2026, 12, 7, 9, 0).astimezone()  # a Monday


# --- every template speaks Spanish --------------------------------------------------------------------------
def test_every_template_with_french_has_spanish():
    """A template, a Refuse, a word table: where French is, Spanish is too (a new one cannot forget it)."""
    src = SCRIPT.read_text()
    missing = []
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Call) and {"fr"} <= {k.arg for k in node.keywords} and \
                "es" not in {k.arg for k in node.keywords}:
            missing.append(node.lineno)
        elif isinstance(node, ast.Dict):
            keys = {k.value for k in node.keys if isinstance(k, ast.Constant)}
            if "fr" in keys and "es" not in keys:
                missing.append(node.lineno)
    assert missing == []


def test_spanish_is_one_of_the_languages(ai, monkeypatch):
    assert ai.LANGS == ("de", "en", "fr", "es")
    monkeypatch.setattr(ai, "SYSLANG", "es")
    assert ai.home_lang() == "es"
    assert ai.apply_prefs(dict(ai.PREFS, language="es"), True, "de") == (True, "es")
    assert ai.P("es", True, de="Gern.", es=("Con mucho gusto.", "Vale.")) == "Con mucho gusto."
    assert ai.P("es", False, de="Gern.", es=("Con mucho gusto.", "Vale.")) == "Vale."


def test_setting_names_and_questions(ai):
    assert ai.label("torch", "es") == "la linterna" and ai.label("wifi", "es") == "el wifi"
    assert all(len(v) == 4 for v in ai.LABEL.values())
    assert all(len(q) == 6 for q in (ai._ON, ai._OFF))
    assert ai.on_off_text("wifi", True, True, "es") == "He activado el wifi."
    assert ai.on_off_text("bluetooth", False, False, "es") == "Desactivado: el Bluetooth."
    assert ai.on_off_text("torch", True, False, "es") == "Luz encendida."
    assert ai.sky(3, "es") == "nublado" and ai.sky(42, "es") == "variable"


# --- times and days, said ------------------------------------------------------------------------------------
@pytest.mark.parametrize("h, m, said", [(7, 30, "a las 7:30"), (7, 0, "a las 7:00"), (1, 0, "a la 1:00"),
                                        (13, 5, "a la 13:05"), (22, 45, "a las 22:45")])
def test_clock_with_its_preposition(ai, h, m, said):
    assert ai.at_clock(h, m, "es") == said
    assert ai.at_clock(7, 30, "de") == "um 7:30 Uhr" and ai.at_clock(7, 30, "fr") == "à 7 h 30"


def test_days_said(ai):
    today = datetime.date(2026, 12, 7)
    assert ai.say_day(today, "es", today) == "hoy"
    assert ai.say_day(today + datetime.timedelta(2), "es", today) == "pasado mañana"
    assert ai.say_day(datetime.date(2026, 12, 11), "es", today) == "el viernes 11 de diciembre"
    assert ai.say_days([1, 3], "es") == "los lunes y miércoles"
    assert ai.say_days([6, 7], "es") == "los sábados y domingos"
    assert ai.say_days([1, 2, 3, 4, 5], "es") == "entre semana"


# --- times and days, heard -----------------------------------------------------------------------------------
@pytest.mark.parametrize("text, clock", [
    ("a las siete y media", (7, 30)),
    ("a las ocho menos cuarto", (7, 45)),
    ("a las nueve y cuarto", (9, 15)),
    ("a las nueve y diez", (9, 10)),
    ("a las 3 de la tarde", (15, 0)),
    ("a las diez de la noche", (22, 0)),
    ("a las 2 de la mañana", (2, 0)),
    ("a la una", (13, 0)),
    ("a las 7:15", (7, 15)),
    ("a las siete y luego", (7, 0)),  # "y" with no minutes after it
])
def test_clock_heard(ai, text, clock):
    assert ai.parse_clock(text) == clock


def test_wake_up_time(ai):
    assert ai.alarm_clock("Despiértame a las seis") == (6, 0)  # early, not in the afternoon
    assert ai.alarm_clock("Pon la alarma para las siete y media") == (7, 30)


@pytest.mark.parametrize("text, offset, days", [
    ("hoy", 0, 1), ("esta tarde", 0, 1), ("mañana", 1, 1), ("mañana por la mañana", 1, 1),
    ("pasado mañana", 2, 1), ("el viernes", 4, 1), ("el lunes que viene", 7, 1), ("la semana que viene", 7, 7),
    ("esta semana", 0, 7), ("el fin de semana", 5, 2), ("el 9 de diciembre", 2, 1),
])
def test_days_heard(ai, text, offset, days):
    today = datetime.date(2026, 12, 7)
    assert ai.parse_day(text, today) == (today + datetime.timedelta(offset), days)


def test_a_date_already_past_is_next_year(ai):
    today = datetime.date(2026, 12, 7)
    assert ai.parse_day("el 5 de marzo", today) == (datetime.date(2027, 3, 5), 1)
    assert ai.parse_day("a las 8 de la mañana", today) is None  # the morning is no day


@pytest.mark.parametrize("text, days", [("todos los días", list(range(1, 8))), ("entre semana", [1, 2, 3, 4, 5]),
                                        ("los fines de semana", [6, 7]), ("los lunes y los miércoles", [1, 3]),
                                        ("cada viernes", [5]), ("mañana", [])])
def test_alarm_days(ai, text, days):
    assert ai.alarm_days(text) == days


@pytest.mark.parametrize("text, minutes", [("en veinte minutos", 20), ("dentro de una hora", 60),
                                           ("en media hora", 30), ("en 5 minutos", 5)])
def test_alarm_in(ai, text, minutes):
    assert ai.alarm_in(text, NOW) == NOW + datetime.timedelta(minutes=minutes)


# --- what a request is -----------------------------------------------------------------------------------------
@pytest.mark.parametrize("text, model, intent", [
    ("Pon un temporizador de diez minutos", "timer", "timer"),
    ("¿Cuánto queda del temporizador?", "question", "timer"),
    ("Pon un temporizador", "timer", "question"),  # no length
    ("Despiértame a las siete", "setting", "alarm"),
    ("¿Qué tiempo hace mañana en Madrid?", "question", "weather"),
    ("Llévame a la estación", "other", "maps"),
    ("Haz una foto", "other", "photo"),
    ("¿Qué día es hoy?", "time", "date"),
    ("¿Cómo se dice gracias en alemán?", "question", "translate"),
    ("¿Tengo mensajes nuevos?", "message", "news"),
    ("¿Cuántos datos me quedan?", "question", "stats"),
    ("¿Qué está sonando?", "question", "music"),
    ("Graba una nota de voz", "other", "music"),
    ("¿Cuándo llamó Ana?", "call", "question"),
])
def test_rules(ai, monkeypatch, text, model, intent):
    monkeypatch.setattr(ai, "find_app", lambda name: None)
    assert ai.rules(text, model) == intent


def test_place_route_app_and_language(ai):
    assert ai.weather_place("¿Qué tiempo hace en Madrid mañana?") == "Madrid"
    assert ai.weather_place("¿Qué tiempo hace en el norte?") is None
    assert ai.maps_request("Llévame a la estación") == ("dest", "estación")
    assert ai.maps_request("¿Dónde estoy?") == ("here", None)
    assert ai.app_target("Abre la aplicación Cámara") == "Cámara"
    assert ai.target_language("¿Cómo se dice gracias en alemán?", "es") == "de"
    assert ai.file_query("Busca el archivo llamado factura") == "factura"


def test_answers_and_counting(ai):
    assert ai.is_yes("Sí, claro") and ai.is_yes("Vale") and ai.is_yes("Sí, por favor") and not ai.is_yes("Nunca")
    assert not ai.is_yes("Vale, pero llama a mi madre")  # a yes inside a longer sentence confirms nothing
    assert ai.NO.search("No, incorrecto")
    assert ai.ordinal("el segundo", 3) == 1 and ai.ordinal("el último", 3) == 2 and ai.ordinal("la tercera", 3) == 2
    assert ai.episode_number("el penúltimo episodio") == 2
    assert ai.style_of("¿Podría usted apagar la luz?") == "formal"
    assert ai.style_of("¿Me dices tu opinión?") == "casual"


def test_setting_state_asked(ai, monkeypatch):
    monkeypatch.setattr(ai, "state", lambda name: name == "wifi" or 40)
    assert ai.state_answer("¿Está el wifi activado?", False, "es") == "Sí, el wifi: activado."
    assert ai.state_answer("¿Está el brillo alto?", False, "es") == "El brillo está al 40 por ciento."
    assert ai.state_answer("Activa el wifi", False, "es") is None  # no question


@pytest.mark.parametrize("text, number", [("Llama a la policía", "112"), ("Llama a los bomberos", "112"),
                                          ("Marca el 112", "112")])
def test_emergency_in_spanish(ai, calls, text, number):
    assert ai.emergency_request(text) == (number, "es")
    assert ai.emergency_request("¿Cuál es el número de emergencias?") is None  # a question


# --- a conversation -------------------------------------------------------------------------------------------
@pytest.mark.parametrize("stage1, text, said", [
    ("battery - casual es", "¿Cuánta batería me queda?", "80 por ciento."),
    ("battery - formal es", "¿Podría decirme cuánta batería queda, por favor?", "La batería está al 80 por ciento."),
])
def test_a_spanish_request_is_answered_in_spanish(ai, dialog, monkeypatch, stage1, text, said):
    spoken, voices = dialog[0], []
    monkeypatch.setattr(ai, "speak", lambda t, lang, then=None: (spoken.append((t, then)), voices.append(lang)))
    ai.forget()
    monkeypatch.setattr(ai, "SYSLANG", "es")
    monkeypatch.setattr(ai, "llm", lambda *a, **k: stage1)
    monkeypatch.setattr(ai, "battery", lambda: (80, False))
    r = ai.Round()
    ai.CURRENT = r
    r.handle(text)
    assert spoken[-1][0] == said and voices[-1] == "es"


def test_thanks_in_spanish(ai, dialog, monkeypatch):
    spoken, voices = dialog[0], []
    monkeypatch.setattr(ai, "speak", lambda t, lang, then=None: (spoken.append((t, then)), voices.append(lang)))
    monkeypatch.setattr(ai, "SYSLANG", "es")
    r = ai.Round()
    r.kind, r.style = "follow", "casual"
    assert r.closing("Gracias, adiós") is True
    assert spoken[-1][0] == "De nada." and voices[-1] == "es"


def test_the_time_and_date_in_spanish(ai, monkeypatch):
    class Now(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 7, 9, 5)
    monkeypatch.setattr(ai.datetime, "datetime", Now)
    assert ai.reply_basic("time", True, "es") == "Son las 09:05."
    assert ai.reply_basic("date", True, "es") == "Hoy es lunes, 7 de diciembre de 2026."
    assert ai.reply_basic("date", False, "es") == "Lunes, 7 de diciembre."


def test_spanish_events(ai, cal):
    evs = ai.events(datetime.datetime.combine(TODAY, datetime.time()).astimezone(),
                    datetime.datetime.combine(TODAY, datetime.time()).astimezone() + datetime.timedelta(1))
    assert ai.say_events(evs, "es", TODAY) == "a las 10:00 Zahnarzt y a las 15:00 Elternabend"
    assert ai.when_words(evs[0].start, False, "es", TODAY + datetime.timedelta(-3), bare=True).endswith("a las 10:00")
