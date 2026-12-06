# plinius-speech-numbers.c: numbers, times, dates, prices, percentages and degrees written out in
# words for the Pocket TTS voices, which cannot read digits outside English. Per language (de, fr,
# es, it, pt in Brazil and Portugal, nl; en only its times): cardinals with their forms (a number
# agrees with the noun after it: "eine Stunde", "veintiún años", "duas horas"), thousands
# separators and decimals, long numbers and leading zeros digit by digit, ranges, negative
# numbers, and the text around them unchanged.

import functools

import pytest

from dhw_harness import PKG, build_harness, run

NUMBERS = PKG / "plinius-speech" / "plinius-speech-numbers.c"

HARNESS = r"""
#include <stdio.h>
#include "plinius-speech-numbers.h"

/* <language>|<locale>|<text>; "-" for NULL */
int main(int argc, char **argv)
{
	for (int i = 1; i < argc; i++) {
		char **a = g_strsplit(argv[i], "|", 3);
		const char *lang = strcmp(a[0], "-") ? a[0] : NULL, *text = strcmp(a[2], "-") ? a[2] : NULL;
		char *s = numbers_spell(text, lang, *a[1] ? a[1] : NULL);
		printf("%s\n", s ? s : "(null)");
		g_free(s);
		g_strfreev(a);
	}
	return 0;
}
"""


@pytest.fixture(scope="module")
def spell(tmp_path_factory):
    d = tmp_path_factory.mktemp("speech-numbers")
    exe = build_harness(d, "speech_numbers", HARNESS, flags=[str(NUMBERS), f"-I{NUMBERS.parent}"])

    def run_one(lang, locale, text):
        return run(exe, f"{lang}|{locale}|{text}").stdout.rstrip("\n")
    return run_one


@pytest.mark.parametrize("lang,locale,text,said", [
    ('de', '', '0 1 21 99 100 101 111 999 1000 1001 2024 12000 100000 1.234.567',
     'null eins einundzwanzig neunundneunzig hundert hunderteins hundertelf neunhundertneunundneunzig tausend tausendeins zweitausendvierundzwanzig zwölftausend hunderttausend eine Million zweihundertvierunddreißigtausendfünfhundertsiebenundsechzig'),
    ('de', '', '1000000 2000000 1000000000 3000000000 999999999999 1000000000000',
     'eine Million zwei Millionen eins null null null null null null null null null drei null null null null null null null null null neun neun neun neun neun neun neun neun neun neun neun neun eins null null null null null null null null null null null null'),
    ('de', '', '3,5 und 3,05 und 3,125 und -4 und −7 und 0123 und 1234567890',
     'drei Komma fünf und drei Komma null fünf und drei Komma eins zwei fünf und minus vier und minus sieben und null eins zwei drei und eins zwei drei vier fünf sechs sieben acht neun null'),
    ('de', '', '12% und 12 % und 20°C und 5° und 1 °C',
     'zwölf Prozent und zwölf Prozent und zwanzig Grad Celsius und fünf Grad und ein Grad Celsius'),
    ('de', '', '7:05 0:00 23:59 12.30 Uhr 9:00 Uhr 25:00 7:5',
     'sieben Uhr fünf null Uhr dreiundzwanzig Uhr neunundfünfzig zwölf Uhr dreißig neun Uhr fünfundzwanzig:null null sieben:fünf'),
    ('de', '', 'am 24.12. am 24.12.2026 am 1.1.1999 am 2026-12-24 am 24. Dezember am 24/12/2026 am 32.13.',
     'am vierundzwanzigsten Dezember am vierundzwanzigsten Dezember zweitausendsechsundzwanzig am ersten Januar neunzehnhundertneunundneunzig am vierundzwanzigsten Dezember zweitausendsechsundzwanzig am vierundzwanzigsten Dezember am vierundzwanzigsten Dezember zweitausendsechsundzwanzig am zweiunddreißig Komma dreizehn.'),
    ('de', '', '49,90 € und € 5 und 5 Euro und 1 € und 0,99 € und $3.50 und 1 EUR und 2 euros',
     'neunundvierzig Euro neunzig und fünf Euro und fünf Euro und ein Euro und neunundneunzig Cent und drei Dollar fünfzig und ein Euro und zwei Euro'),
    ('de', '', '10–12 Uhr und 10-12 und Seite 3 bis 4 und 1.5 und 1.500 und 1.5.',
     'zehn bis zwölf Uhr und zehn bis zwölf und Seite drei bis vier und eins Komma fünf und tausendfünfhundert und ersten Mai'),
    ('de', '', 'Raum4 und 4b und x2y',
     'Raum vier und vier b und x zwei y'),
    ('en', '', '7:30 7:05 12:00 0:15 13:45 9:00 3 apples and 1.5',
     "seven thirty seven oh five twelve o'clock zero fifteen thirteen forty-five nine o'clock 3 apples and 1.5"),
    ('fr', '', '21 heures et 7h30 et 7:30 et 0h05 et le 24/12/2026 et le 1/1/2026 et le 1.1.',
     'vingt et une heures et sept heures trente et sept heures trente et zéro heure cinq et le vingt-quatre décembre deux mille vingt-six et le premier janvier deux mille vingt-six et le premier janvier'),
    ('fr', '', '49,90 € et 1 234 et 12 % et 3,5 et -2 et 20°C et 1 €',
     'quarante-neuf euros quatre-vingt-dix et mille deux cent trente-quatre et douze pour cent et trois virgule cinq et moins deux et vingt degrés Celsius et un euro'),
    ('fr', '', 'de 10 à 12',
     'de dix à douze'),
    ('es', '', '0 1 21 31 100 101 115 200 500 700 900 1000 2000 21000 100000 1000000 2000000 1000000000',
     'cero uno veintiuno treinta y uno cien ciento uno ciento quince doscientos quinientos setecientos novecientos mil dos mil veintiún mil cien mil un millón dos millones uno cero cero cero cero cero cero cero cero cero'),
    ('es', '', '7:30 y 1:00 y 24/12/2026 y 1,5 y 49,90 € y 1 € y 12 % y -3 y 20°C',
     'siete y treinta y una en punto y veinticuatro de diciembre de dos mil veintiséis y uno coma cinco y cuarenta y nueve euros con noventa y un euro y doce por ciento y menos tres y veinte grados Celsius'),
    ('es', '', '21 casas y 1 casa',
     'veintiuna casas y una casa'),
    ('it', '', '0 1 3 21 23 28 33 100 101 108 180 1000 1001 2000 3000 23000 1000000 2000000 1000000000',
     'zero uno tre ventuno ventitré ventotto trentatré cento centouno centotto centottanta mille milleuno duemila tremila ventitremila un milione due milioni uno zero zero zero zero zero zero zero zero zero'),
    ('it', '', '7:30 e 1:00 e 24/12/2026 e 1/1/2026 e 1,5 e 49,90 € e 1 € e 12 % e -3',
     'sette e trenta e una e ventiquattro dicembre duemilaventisei e primo gennaio duemilaventisei e uno virgola cinque e quarantanove euro e novanta e un euro e dodici per cento e meno tre'),
    ('pt', 'pt_BR', '0 1 2 16 17 19 21 100 101 200 300 1000 2000 2001 100000 1000000 2000000 1000000000',
     'zero um dois dezesseis dezessete dezenove vinte e um cem cento e um duzentos trezentos mil dois mil dois mil e um cem mil um milhão dois milhões um zero zero zero zero zero zero zero zero zero'),
    ('pt', 'pt_BR', '7:30 e 1:00 e 24/12/2026 e 1/1/2026 e 1,5 e 49,90 € e 1 € e 12 % e -3 e 2 horas',
     'sete e trinta e uma hora e vinte e quatro de dezembro de dois mil e vinte e seis e primeiro de janeiro de dois mil e vinte e seis e um vírgula cinco e quarenta e nove euros e noventa e um euro e doze por cento e menos três e duas horas'),
    ('pt', 'pt_PT', '16 17 19 7:30 1,5 2 €',
     'dezasseis dezassete dezanove sete e trinta um vírgula cinco dois euros'),
    ('nl', '', '0 1 21 99 100 101 1000 1100 1999 2000 2026 1000000 2000000 1000000000',
     'nul een eenentwintig negenennegentig honderd honderdeen duizend elfhonderd negentienhonderd negenennegentig tweeduizend tweeduizend zesentwintig een miljoen twee miljoen een nul nul nul nul nul nul nul nul nul'),
    ('nl', '', '7:30 en 7.30 uur en 0:05 en 24-12-2026 en 24/12/2026 en 1.1.1999 en 49,90 € en 1 € en 12 % en -3 en 10 tot 12',
     'zeven uur dertig en zeven uur dertig en nul uur vijf en vierentwintig december tweeduizend zesentwintig en vierentwintig december tweeduizend zesentwintig en een januari negentienhonderd negenennegentig en negenenveertig euro negentig en een euro en twaalf procent en min drie en tien tot twaalf'),
    ('nl', '', 'in 1999 en in 2026 en in 1100 en 1.000',
     'in negentienhonderd negenennegentig en in tweeduizend zesentwintig en in elfhonderd en duizend'),
    ('ru', '', '12:30 и 5 рублей',
     '12:30 и 5 рублей'),
    ('fr', '', '21 heures et 1 heure et 1 jour et 1 page et 1 000 000 de personnes',
     'vingt et une heures et une heure et un jour et une page et un million de personnes'),
    ('de', '', '1 Haus, 1 Stunde, 1 von 3, 1-2 Stunden, 21 Tage, 1 Uhr, um 1 und 2 Euro, 101 Seiten, 1 Million',
     'ein Haus, eine Stunde, eins von drei, ein bis zwei Stunden, einundzwanzig Tage, ein Uhr, um eins und zwei Euro, hundertein Seiten, eine Million'),
    ('es', '', '21 casas y 1 casa y 21 años y 1 hora y 21 horas y 1 y 2 y 1 de mayo y 200 personas y 1 euro',
     'veintiuna casas y una casa y veintiún años y una hora y veintiuna horas y uno y dos y uno de mayo y doscientas personas y un euro'),
    ('it', '', '1 giorno e 1 ora e 21 ore e 1 e 2',
     'un giorno e una ora e ventuna ore e uno e due'),
    ('pt', 'pt_BR', '2 horas e 1 hora e 1 dia e 22 pessoas e 200 páginas',
     'duas horas e uma hora e um dia e vinte e duas pessoas e duzentas páginas'),
    ('nl', '', '24-12-2026 en 10-12 en 1-1-1999',
     'vierentwintig december tweeduizend zesentwintig en tien tot twaalf en een januari negentienhonderd negenennegentig'),
    ('de', '', '24-12-2026 und 3-4 Tage',
     'vierundzwanzigsten Dezember zweitausendsechsundzwanzig und drei bis vier Tage'),
    ('es', '', '1 canción y 2 ciudades y 1 día y 1 problema y 300 euros y 300 noches',
     'una canción y dos ciudades y un día y un problema y trescientos euros y trescientas noches'),
    ('it', '', '1 canzone e 1 problema e 1 casa e 1 stazione',
     'un canzone e un problema e una casa e una stazione'),
    ('pt', 'pt_BR', '1 casa e 1 dia e 2 canções e 200 problemas e 1 e 2',
     'uma casa e um dia e duas canções e duzentos problemas e um e dois'),
    ('fr', '', '0, 1, 21, 71, 80, 81, 91, 100, 101, 200, 201, 1000, 2000, 1 000 000, 2000000, 1000000000, et 91 99 100',
     'zéro, un, vingt et un, soixante et onze, quatre-vingts, quatre-vingt-un, quatre-vingt-onze, cent, cent un, deux cents, deux cent un, mille, deux mille, un million, deux millions, un zéro zéro zéro zéro zéro zéro zéro zéro zéro, et quatre-vingt-onze quatre-vingt-dix-neuf mille cent'),
    # Billions, cents alone, dollars, no-break spaces as thousands separators
    ('de', '', '1.000.000.000 und 2.000.000.000 und 3.3. 7.7. 8.8. und 1234567890123,5 und € x',
     'eine Milliarde und zwei Milliarden und dritten März siebten Juli achten August und eins zwei drei vier fünf sechs sieben acht neun null eins zwei drei fünf und € x'),
    ('fr', '', '1 000 000 000 et 2 000 000 000 et 0,50 € et 0,01 € et $0.05 et 2 $ et 7h et 1\xa0234 et 1\u202f234',
     'un milliard et deux milliards et cinquante centimes et un centime et cinq cents et deux dollars et sept heures et mille deux cent trente-quatre et mille deux cent trente-quatre'),
    ('es', '', '1.000.000.000 y 2.000.000.000 y 0,50 € y 0,01 € y 1 $ y 2 $',
     'mil millones y dos mil millones y cincuenta céntimos y un céntimo y un dólar y dos dólares'),
    ('it', '', '1.000.000.000 e 2.000.000.000 e 200 e 103 e 0,50 € e 0,01 € e 1 $ e 2 $',
     'un miliardo e due miliardi e duecento e centotré e cinquanta centesimi e un centesimo e un dollaro e due dollari'),
    ('pt', 'pt_BR', '1.000.000.000 e 2.000.000.000 e 1.000.001 e 1.234.567 e 0,50 € e 0,01 € e 1 $ e 2 $',
     'um bilhão e dois bilhões e um milhão e um e um milhão duzentos e trinta e quatro mil quinhentos e sessenta e sete e cinquenta centavos e um centavo e um dólar e dois dólares'),
    ('pt', 'pt_PT', '0,50 € e 0,01 € e $0.50',
     'cinquenta cêntimos e um cêntimo e cinquenta centavos'),
    ('nl', '', '1.000.000.000 en 2.000.000.000 en 200 en 0,50 € en 0,01 €',
     'een miljard en twee miljard en tweehonderd en vijftig cent en een cent'),
    ('en', '', '13 apples',
     '13 apples'),
    ('pt', 'pt_BR', '1.000.000.001',
     'um bilhão e um'),
    ('pt', 'pt_PT', '1.000.000.000 e 2.000.000.000',
     'mil milhões e dois mil milhões'),
])
def test_spelled(spell, lang, locale, text, said):
    assert spell(lang, locale, text) == said


@pytest.mark.parametrize("lang,text,said", [
    ("ru", "12:30", "12:30"),        # a language without rules: unchanged
    ("-", "12", "12"),               # no language
    ("de", "-", "(null)"),           # no text
    ("de", "", ""),
    ("en", "7:30 and -5", "seven thirty and -5"),   # English: only times
])
def test_without_rules(spell, lang, text, said):
    assert spell(lang, "", text) == said
