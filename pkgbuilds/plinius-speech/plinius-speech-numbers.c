/*
 * Numbers in words for voices that cannot read digits.
 *
 * Pocket TTS was trained on text with every number written out: outside English, digits make it
 * stammer. Before such a voice speaks, numbers_spell() writes out what a text has in digits:
 * whole numbers (with thousands separators, negative), decimals, times (7:30, 7.30 Uhr, 7h30),
 * dates (24.12., 24.12.2026, 24/12/2026, 2026-12-24, and the German "24. Dezember"), prices
 * (49,90 €, $5), percentages and degrees. A number of ten digits or more, or with a leading
 * zero (a phone number, a code), is read digit by digit. Each language has its own rules for
 * the words: "einundzwanzig", "vingt et un", "veintiún euros", "ventuno", "vinte e um",
 * "eenentwintig".
 *
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

#include "plinius-speech-numbers.h"
#include <string.h>

/* How a number agrees with what follows it: counting ("eins", "uno"), before a masculine noun
 * ("ein Euro", "un euro"), before a feminine one ("une heure", "uma hora") */
typedef enum { FORM_COUNT, FORM_MASC, FORM_FEM } Form;

/* Largest number read as a number; above it, digit by digit */
#define MAX_NUMBER 999999999999LL

typedef struct _Lang Lang;

struct _Lang {
  const char *code;
  gboolean variant;                                   /* pt_PT spellings */
  void (*cardinal) (const Lang *l, gint64 n, Form f, GString *o);
  void (*year) (const Lang *l, gint64 n, GString *o); /* NULL: as a number */
  void (*day) (const Lang *l, int d, GString *o);     /* the day of a date */
  void (*time) (const Lang *l, int h, int m, GString *o);
  void (*money) (const Lang *l, gint64 units, int cents, gboolean dollar, GString *o);
  const char *comma, *minus, *to;                     /* "Komma", "minus", "bis" */
  const char *percent;
  Form percent_form;
  const char *degree, *degrees;
  const char *const *months;
  const char *date_join;                              /* between day, month and year */
  const char *hour_word;                              /* the word a time may be followed by */
  gboolean dates;                                     /* FALSE: dates stay as written */
  const char *const *feminine;                        /* feminine nouns a number agrees with */
  const char *const *fem_endings;                     /* endings of most feminine nouns ("-a") */
  const char *const *not_fem;                         /* nouns with such an ending that are not */
  enum { NOUN_NONE, NOUN_CAPITAL, NOUN_ANY } nouns;   /* which words count as nouns ("ein Haus") */
};

static void cardinal (const Lang *l, gint64 n, Form f, GString *o)
{
  l->cardinal (l, n, f, o);
}

/* ---- German ---- */

static const char *const de_units[] = {"null", "eins", "zwei", "drei", "vier", "fünf", "sechs", "sieben", "acht",
                                       "neun", "zehn", "elf", "zwölf", "dreizehn", "vierzehn", "fünfzehn",
                                       "sechzehn", "siebzehn", "achtzehn", "neunzehn"};
static const char *const de_tens[] = {"", "", "zwanzig", "dreißig", "vierzig", "fünfzig", "sechzig", "siebzig",
                                      "achtzig", "neunzig"};

/* 1..99; @one is what a final 1 becomes: "eins", "ein", "eine" */
static void de_below_100 (int n, const char *one, GString *o)
{
  if (n == 1)
    g_string_append (o, one);
  else if (n < 20)
    g_string_append (o, de_units[n]);
  else {
    if (n % 10)
      g_string_append_printf (o, "%sund", n % 10 == 1 ? "ein" : de_units[n % 10]);
    g_string_append (o, de_tens[n / 10]);
  }
}

static void de_below_1000 (int n, const char *one, GString *o)
{
  if (n >= 100) {
    if (n >= 200)
      g_string_append (o, de_units[n / 100]);
    g_string_append (o, "hundert");
  }
  if (n % 100)
    de_below_100 (n % 100, one, o);
}

static const char *de_one (Form f)
{
  return f == FORM_MASC ? "ein" : f == FORM_FEM ? "eine" : "eins";
}

static void de_cardinal (const Lang *l, gint64 n, Form f, GString *o)
{
  if (n == 0) {
    g_string_append (o, "null");
    return;
  }
  int b = n / 1000000000, m = n / 1000000 % 1000, t = n / 1000 % 1000, r = n % 1000;
  gboolean sep = FALSE;
  if (b) {
    if (b == 1)
      g_string_append (o, "eine Milliarde");
    else {
      de_below_1000 (b, "ein", o);
      g_string_append (o, " Milliarden");
    }
    sep = TRUE;
  }
  if (m) {
    if (sep)
      g_string_append_c (o, ' ');
    if (m == 1)
      g_string_append (o, "eine Million");
    else {
      de_below_1000 (m, "ein", o);
      g_string_append (o, " Millionen");
    }
    sep = TRUE;
  }
  if (t || r) {
    if (sep)
      g_string_append_c (o, ' ');
    if (t) {
      if (t > 1)
        de_below_1000 (t, "ein", o);
      g_string_append (o, "tausend");
    }
    if (r)
      de_below_1000 (r, de_one (f), o);
  }
}

/* 1100..1999 in hundreds: "neunzehnhundertneunzig" */
static void de_year (const Lang *l, gint64 y, GString *o)
{
  if (y < 1100 || y > 1999) {
    de_cardinal (l, y, FORM_COUNT, o);
    return;
  }
  de_below_100 (y / 100, "eins", o);
  g_string_append (o, "hundert");
  if (y % 100)
    de_below_100 (y % 100, "eins", o);
}

/* The day as after "am": "ersten", "dritten", "vierundzwanzigsten" */
static void de_day (const Lang *l, int d, GString *o)
{
  if (d == 1)
    g_string_append (o, "ersten");
  else if (d == 3)
    g_string_append (o, "dritten");
  else if (d == 7)
    g_string_append (o, "siebten");
  else if (d == 8)
    g_string_append (o, "achten");
  else {
    de_below_100 (d, "ein", o);
    g_string_append (o, d < 20 ? "ten" : "sten");
  }
}

static void de_time (const Lang *l, int h, int m, GString *o)
{
  de_cardinal (l, h, FORM_MASC, o);
  g_string_append (o, " Uhr");
  if (m) {
    g_string_append_c (o, ' ');
    de_cardinal (l, m, FORM_COUNT, o);
  }
}

static void de_money (const Lang *l, gint64 units, int cents, gboolean dollar, GString *o)
{
  if (units == 0 && cents) {
    de_cardinal (l, cents, FORM_MASC, o);
    g_string_append (o, " Cent");
    return;
  }
  de_cardinal (l, units, FORM_MASC, o);
  g_string_append (o, dollar ? " Dollar" : " Euro");
  if (cents) {
    g_string_append_c (o, ' ');
    de_cardinal (l, cents, FORM_COUNT, o);
  }
}

static const char *const de_months[] = {"Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
                                        "September", "Oktober", "November", "Dezember"};

/* ---- French ---- */

static const char *const fr_units[] = {"zéro", "un", "deux", "trois", "quatre", "cinq", "six", "sept", "huit",
                                       "neuf", "dix", "onze", "douze", "treize", "quatorze", "quinze", "seize"};
static const char *const fr_tens[] = {"", "dix", "vingt", "trente", "quarante", "cinquante", "soixante"};

/* 1..99; @last: nothing follows ("quatre-vingts", but "quatre-vingt mille") */
static void fr_below_100 (int n, Form f, gboolean last, GString *o)
{
  const char *one = f == FORM_FEM ? "une" : "un";
  if (n == 1)
    g_string_append (o, one);
  else if (n < 17)
    g_string_append (o, fr_units[n]);
  else if (n < 20)
    g_string_append_printf (o, "dix-%s", fr_units[n - 10]);
  else if (n < 70) {
    g_string_append (o, fr_tens[n / 10]);
    if (n % 10 == 1)
      g_string_append_printf (o, " et %s", one);
    else if (n % 10)
      g_string_append_printf (o, "-%s", fr_units[n % 10]);
  } else if (n < 80) {
    g_string_append (o, n == 71 ? "soixante et " : "soixante-");
    fr_below_100 (n - 60, f, last, o);
  } else if (n == 80)
    g_string_append (o, last ? "quatre-vingts" : "quatre-vingt");
  else {
    g_string_append (o, "quatre-vingt-");
    fr_below_100 (n - 80, f, last, o);
  }
}

static void fr_below_1000 (int n, Form f, gboolean last, GString *o)
{
  int h = n / 100, r = n % 100;
  if (h) {
    if (h > 1)
      g_string_append_printf (o, "%s ", fr_units[h]);
    g_string_append (o, "cent");
    if (h > 1 && !r && last)
      g_string_append_c (o, 's');
    if (r)
      g_string_append_c (o, ' ');
  }
  if (r)
    fr_below_100 (r, f, last, o);
}

static void fr_cardinal (const Lang *l, gint64 n, Form f, GString *o)
{
  if (n == 0) {
    g_string_append (o, "zéro");
    return;
  }
  int b = n / 1000000000, m = n / 1000000 % 1000, t = n / 1000 % 1000, r = n % 1000;
  const char *sep = "";
  if (b) {
    if (b == 1)
      g_string_append (o, "un milliard");
    else {
      fr_below_1000 (b, FORM_MASC, TRUE, o);
      g_string_append (o, " milliards");
    }
    sep = " ";
  }
  if (m) {
    g_string_append (o, sep);
    if (m == 1)
      g_string_append (o, "un million");
    else {
      fr_below_1000 (m, FORM_MASC, TRUE, o);
      g_string_append (o, " millions");
    }
    sep = " ";
  }
  if (t) {
    g_string_append (o, sep);
    if (t > 1) {
      fr_below_1000 (t, FORM_MASC, FALSE, o);
      g_string_append_c (o, ' ');
    }
    g_string_append (o, "mille");
    sep = " ";
  }
  if (r) {
    g_string_append (o, sep);
    fr_below_1000 (r, f, TRUE, o);
  }
}

static void fr_day (const Lang *l, int d, GString *o)
{
  if (d == 1)
    g_string_append (o, "premier");
  else
    fr_cardinal (l, d, FORM_MASC, o);
}

static void fr_time (const Lang *l, int h, int m, GString *o)
{
  fr_cardinal (l, h, FORM_FEM, o);
  g_string_append (o, h > 1 ? " heures" : " heure");
  if (m) {
    g_string_append_c (o, ' ');
    fr_cardinal (l, m, FORM_FEM, o);
  }
}

static void fr_money (const Lang *l, gint64 units, int cents, gboolean dollar, GString *o)
{
  if (units == 0 && cents) {
    fr_cardinal (l, cents, FORM_MASC, o);
    g_string_append (o, dollar ? (cents > 1 ? " cents" : " cent") : (cents > 1 ? " centimes" : " centime"));
    return;
  }
  fr_cardinal (l, units, FORM_MASC, o);
  g_string_append (o, dollar ? " dollar" : " euro");
  if (units > 1)
    g_string_append_c (o, 's');
  if (cents) {
    g_string_append_c (o, ' ');
    fr_cardinal (l, cents, FORM_MASC, o);
  }
}

static const char *const fr_months[] = {"janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août",
                                        "septembre", "octobre", "novembre", "décembre"};

/* ---- Spanish ---- */

static const char *const es_units[] = {"cero", "uno", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho",
                                       "nueve", "diez", "once", "doce", "trece", "catorce", "quince", "dieciséis",
                                       "diecisiete", "dieciocho", "diecinueve", "veinte", "veintiuno",
                                       "veintidós", "veintitrés", "veinticuatro", "veinticinco", "veintiséis",
                                       "veintisiete", "veintiocho", "veintinueve"};
static const char *const es_tens[] = {"", "", "", "treinta", "cuarenta", "cincuenta", "sesenta", "setenta",
                                      "ochenta", "noventa"};
static const char *const es_hundreds[] = {"", "ciento", "doscient", "trescient", "cuatrocient", "quinient",
                                          "seiscient", "setecient", "ochocient", "novecient"};

static void es_below_100 (int n, Form f, GString *o)
{
  const char *one = f == FORM_MASC ? "un" : f == FORM_FEM ? "una" : "uno";
  if (n == 1)
    g_string_append (o, one);
  else if (n == 21)
    g_string_append (o, f == FORM_MASC ? "veintiún" : f == FORM_FEM ? "veintiuna" : "veintiuno");
  else if (n < 30)
    g_string_append (o, es_units[n]);
  else {
    g_string_append (o, es_tens[n / 10]);
    if (n % 10)
      g_string_append_printf (o, " y %s", n % 10 == 1 ? one : es_units[n % 10]);
  }
}

static void es_below_1000 (int n, Form f, GString *o)
{
  int h = n / 100, r = n % 100;
  if (h == 1)
    g_string_append (o, r ? "ciento" : "cien");
  else if (h)
    g_string_append_printf (o, "%s%s", es_hundreds[h], f == FORM_FEM ? "as" : "os");
  if (h && r)
    g_string_append_c (o, ' ');
  if (r)
    es_below_100 (r, f, o);
}

static void es_below_million (int n, Form f, GString *o)
{
  int t = n / 1000, r = n % 1000;
  if (t) {
    if (t > 1) {
      es_below_1000 (t, f == FORM_FEM ? FORM_FEM : FORM_MASC, o);
      g_string_append_c (o, ' ');
    }
    g_string_append (o, "mil");
    if (r)
      g_string_append_c (o, ' ');
  }
  if (r)
    es_below_1000 (r, f, o);
}

static void es_cardinal (const Lang *l, gint64 n, Form f, GString *o)
{
  if (n == 0) {
    g_string_append (o, "cero");
    return;
  }
  /* A thousand millions, not a billion: "mil millones" */
  int m = n / 1000000, r = n % 1000000;
  if (m) {
    if (m == 1)
      g_string_append (o, "un millón");
    else {
      es_below_million (m, FORM_MASC, o);
      g_string_append (o, " millones");
    }
    if (r)
      g_string_append_c (o, ' ');
  }
  if (r)
    es_below_million (r, f, o);
}

static void es_day (const Lang *l, int d, GString *o)
{
  es_cardinal (l, d, FORM_COUNT, o);
}

static void es_time (const Lang *l, int h, int m, GString *o)
{
  es_cardinal (l, h, FORM_FEM, o);
  if (m) {
    g_string_append (o, " y ");
    es_cardinal (l, m, FORM_COUNT, o);
  } else
    g_string_append (o, " en punto");
}

static void es_money (const Lang *l, gint64 units, int cents, gboolean dollar, GString *o)
{
  if (units == 0 && cents) {
    es_cardinal (l, cents, FORM_MASC, o);
    g_string_append (o, dollar ? (cents > 1 ? " centavos" : " centavo") : (cents > 1 ? " céntimos" : " céntimo"));
    return;
  }
  es_cardinal (l, units, FORM_MASC, o);
  if (dollar)
    g_string_append (o, units == 1 ? " dólar" : " dólares");
  else
    g_string_append (o, units == 1 ? " euro" : " euros");
  if (cents) {
    g_string_append (o, " con ");
    es_cardinal (l, cents, FORM_COUNT, o);
  }
}

static const char *const es_months[] = {"enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
                                        "septiembre", "octubre", "noviembre", "diciembre"};

/* ---- Italian ---- */

static const char *const it_units[] = {"zero", "uno", "due", "tre", "quattro", "cinque", "sei", "sette", "otto",
                                       "nove", "dieci", "undici", "dodici", "tredici", "quattordici", "quindici",
                                       "sedici", "diciassette", "diciotto", "diciannove"};
static const char *const it_tens[] = {"", "", "venti", "trenta", "quaranta", "cinquanta", "sessanta", "settanta",
                                      "ottanta", "novanta"};

static const char *it_one (Form f)
{
  return f == FORM_MASC ? "un" : f == FORM_FEM ? "una" : "uno";
}

/* 1..99; a compound ending in 3 is stressed ("ventitré") */
static void it_below_100 (int n, Form f, GString *o)
{
  if (n < 20) {
    g_string_append (o, n == 1 ? it_one (f) : it_units[n]);
    return;
  }
  int u = n % 10;
  g_string_append (o, it_tens[n / 10]);
  if (u == 1 || u == 8) /* "ventuno", "trentotto" */
    g_string_truncate (o, o->len - 1);
  if (u == 1)
    g_string_append (o, it_one (f));
  else if (u == 3)
    g_string_append (o, "tré");
  else if (u)
    g_string_append (o, it_units[u]);
}

static void it_below_1000 (int n, Form f, GString *o)
{
  int h = n / 100, r = n % 100;
  if (h) {
    if (h > 1)
      g_string_append (o, it_units[h]);
    g_string_append (o, "cento");
    if (r == 8 || r / 10 == 8) /* "centotto", "centottanta" */
      g_string_truncate (o, o->len - 1);
  }
  if (h && r == 3)
    g_string_append (o, "tré");
  else if (r)
    it_below_100 (r, f, o);
}

static void it_cardinal (const Lang *l, gint64 n, Form f, GString *o)
{
  if (n == 0) {
    g_string_append (o, "zero");
    return;
  }
  int b = n / 1000000000, m = n / 1000000 % 1000, t = n / 1000 % 1000, r = n % 1000;
  const char *sep = "";
  if (b) {
    if (b == 1)
      g_string_append (o, "un miliardo");
    else {
      it_below_1000 (b, FORM_MASC, o);
      g_string_append (o, " miliardi");
    }
    sep = " ";
  }
  if (m) {
    g_string_append (o, sep);
    if (m == 1)
      g_string_append (o, "un milione");
    else {
      it_below_1000 (m, FORM_MASC, o);
      g_string_append (o, " milioni");
    }
    sep = " ";
  }
  if (t || r)
    g_string_append (o, sep);
  if (t == 1)
    g_string_append (o, "mille");
  else if (t) {
    it_below_1000 (t, FORM_MASC, o); /* "ventunmila" */
    if (g_str_has_suffix (o->str, "tré")) /* stressed only at the end: "ventitremila" */
      g_string_truncate (o, o->len - strlen ("é")), g_string_append_c (o, 'e');
    g_string_append (o, "mila");
  }
  if (r)
    it_below_1000 (r, f, o);
}

static void it_day (const Lang *l, int d, GString *o)
{
  if (d == 1)
    g_string_append (o, "primo");
  else
    it_cardinal (l, d, FORM_COUNT, o);
}

static void it_time (const Lang *l, int h, int m, GString *o)
{
  it_cardinal (l, h, FORM_FEM, o);
  if (m) {
    g_string_append (o, " e ");
    it_cardinal (l, m, FORM_COUNT, o);
  }
}

static void it_money (const Lang *l, gint64 units, int cents, gboolean dollar, GString *o)
{
  if (units == 0 && cents) {
    it_cardinal (l, cents, FORM_MASC, o);
    g_string_append (o, cents > 1 ? " centesimi" : " centesimo");
    return;
  }
  it_cardinal (l, units, FORM_MASC, o);
  if (dollar)
    g_string_append (o, units == 1 ? " dollaro" : " dollari");
  else
    g_string_append (o, " euro");
  if (cents) {
    g_string_append (o, " e ");
    it_cardinal (l, cents, FORM_COUNT, o);
  }
}

static const char *const it_months[] = {"gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio",
                                        "agosto", "settembre", "ottobre", "novembre", "dicembre"};

/* ---- Portuguese ---- */

static const char *const pt_units[] = {"zero", "um", "dois", "três", "quatro", "cinco", "seis", "sete", "oito",
                                       "nove", "dez", "onze", "doze", "treze", "catorze", "quinze", "dezesseis",
                                       "dezessete", "dezoito", "dezenove"};
static const char *const pt_units_pt[] = {[16] = "dezasseis", [17] = "dezassete", [19] = "dezanove"};
static const char *const pt_tens[] = {"", "", "vinte", "trinta", "quarenta", "cinquenta", "sessenta", "setenta",
                                      "oitenta", "noventa"};
static const char *const pt_hundreds[] = {"", "cento", "duzent", "trezent", "quatrocent", "quinhent", "seiscent",
                                          "setecent", "oitocent", "novecent"};

static void pt_unit (const Lang *l, int n, Form f, GString *o)
{
  if (n == 1 && f == FORM_FEM)
    g_string_append (o, "uma");
  else if (n == 2 && f == FORM_FEM)
    g_string_append (o, "duas");
  else if (l->variant && n < 20 && pt_units_pt[n])
    g_string_append (o, pt_units_pt[n]);
  else
    g_string_append (o, pt_units[n]);
}

static void pt_below_100 (const Lang *l, int n, Form f, GString *o)
{
  if (n < 20) {
    pt_unit (l, n, f, o);
    return;
  }
  g_string_append (o, pt_tens[n / 10]);
  if (n % 10) {
    g_string_append (o, " e ");
    pt_unit (l, n % 10, f, o);
  }
}

static void pt_below_1000 (const Lang *l, int n, Form f, GString *o)
{
  int h = n / 100, r = n % 100;
  if (n == 100) {
    g_string_append (o, "cem");
    return;
  }
  if (h == 1)
    g_string_append (o, "cento");
  else if (h)
    g_string_append_printf (o, "%s%s", pt_hundreds[h], f == FORM_FEM ? "as" : "os");
  if (h && r)
    g_string_append (o, " e ");
  if (r)
    pt_below_100 (l, r, f, o);
}

/* "mil e cem", "mil e vinte", but "mil duzentos e trinta" */
static void pt_below_million (const Lang *l, int n, Form f, GString *o)
{
  int t = n / 1000, r = n % 1000;
  if (t) {
    if (t > 1) {
      pt_below_1000 (l, t, f, o);
      g_string_append_c (o, ' ');
    }
    g_string_append (o, "mil");
    if (r)
      g_string_append (o, r < 100 || r % 100 == 0 ? " e " : " ");
  }
  if (r)
    pt_below_1000 (l, r, f, o);
}

static void pt_cardinal (const Lang *l, gint64 n, Form f, GString *o)
{
  if (n == 0) {
    g_string_append (o, "zero");
    return;
  }
  int b = l->variant ? 0 : n / 1000000000;
  int m = l->variant ? n / 1000000 : n / 1000000 % 1000, r = n % 1000000;
  /* Brazil has the short scale ("um bilhão"), Portugal says "mil milhões" */
  if (b) {
    if (b == 1)
      g_string_append (o, "um bilhão");
    else {
      pt_below_1000 (l, b, FORM_MASC, o);
      g_string_append (o, " bilhões");
    }
    /* "e" before the last part when it is below 100 or whole hundreds ("um bilhão e um") */
    if (m || r)
      g_string_append (o, !m && (r < 100 || r % 100 == 0) ? " e " : " ");
  }
  if (m) {
    if (m == 1)
      g_string_append (o, "um milhão");
    else {
      pt_below_million (l, m, FORM_MASC, o);
      g_string_append (o, " milhões");
    }
    if (r)
      g_string_append (o, r < 100 || r % 100 == 0 ? " e " : " ");
  }
  if (r)
    pt_below_million (l, r, f, o);
}

static void pt_day (const Lang *l, int d, GString *o)
{
  if (d == 1)
    g_string_append (o, "primeiro");
  else
    pt_cardinal (l, d, FORM_COUNT, o);
}

static void pt_time (const Lang *l, int h, int m, GString *o)
{
  pt_cardinal (l, h, FORM_FEM, o);
  if (m) {
    g_string_append (o, " e ");
    pt_cardinal (l, m, FORM_COUNT, o);
  } else
    g_string_append (o, h == 1 ? " hora" : " horas");
}

static void pt_money (const Lang *l, gint64 units, int cents, gboolean dollar, GString *o)
{
  if (units == 0 && cents) {
    pt_cardinal (l, cents, FORM_MASC, o);
    if (dollar || !l->variant)
      g_string_append (o, cents > 1 ? " centavos" : " centavo");
    else
      g_string_append (o, cents > 1 ? " cêntimos" : " cêntimo");
    return;
  }
  pt_cardinal (l, units, FORM_MASC, o);
  if (dollar)
    g_string_append (o, units == 1 ? " dólar" : " dólares");
  else
    g_string_append (o, units == 1 ? " euro" : " euros");
  if (cents) {
    g_string_append (o, " e ");
    pt_cardinal (l, cents, FORM_MASC, o);
  }
}

static const char *const pt_months[] = {"janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho",
                                        "agosto", "setembro", "outubro", "novembro", "dezembro"};

/* ---- Dutch ---- */

static const char *const nl_units[] = {"nul", "een", "twee", "drie", "vier", "vijf", "zes", "zeven", "acht",
                                       "negen", "tien", "elf", "twaalf", "dertien", "veertien", "vijftien",
                                       "zestien", "zeventien", "achttien", "negentien"};
static const char *const nl_tens[] = {"", "", "twintig", "dertig", "veertig", "vijftig", "zestig", "zeventig",
                                      "tachtig", "negentig"};

/* 1..99: "eenentwintig", "tweeëntwintig" */
static void nl_below_100 (int n, GString *o)
{
  if (n < 20) {
    g_string_append (o, nl_units[n]);
    return;
  }
  if (n % 10) {
    const char *u = nl_units[n % 10];
    g_string_append_printf (o, "%s%s", u, u[strlen (u) - 1] == 'e' ? "ën" : "en");
  }
  g_string_append (o, nl_tens[n / 10]);
}

static void nl_below_1000 (int n, GString *o)
{
  if (n >= 100) {
    if (n >= 200)
      g_string_append (o, nl_units[n / 100]);
    g_string_append (o, "honderd");
  }
  if (n % 100)
    nl_below_100 (n % 100, o);
}

static void nl_cardinal (const Lang *l, gint64 n, Form f, GString *o)
{
  if (n == 0) {
    g_string_append (o, "nul");
    return;
  }
  int b = n / 1000000000, m = n / 1000000 % 1000, t = n / 1000 % 1000, r = n % 1000;
  const char *sep = "";
  if (b) {
    nl_below_1000 (b, o);
    g_string_append (o, " miljard");
    sep = " ";
  }
  if (m) {
    g_string_append (o, sep);
    nl_below_1000 (m, o);
    g_string_append (o, " miljoen");
    sep = " ";
  }
  if (t || r)
    g_string_append (o, sep);
  if (t) {
    if (t > 1)
      nl_below_1000 (t, o);
    g_string_append (o, "duizend");
    if (r)
      g_string_append_c (o, ' ');
  }
  if (r)
    nl_below_1000 (r, o);
}

/* 1100..1999 in hundreds: "negentienhonderd negentig" */
static void nl_year (const Lang *l, gint64 y, GString *o)
{
  if (y < 1100 || y > 1999) {
    nl_cardinal (l, y, FORM_COUNT, o);
    return;
  }
  nl_below_100 (y / 100, o);
  g_string_append (o, "honderd");
  if (y % 100) {
    g_string_append_c (o, ' ');
    nl_below_100 (y % 100, o);
  }
}

static void nl_day (const Lang *l, int d, GString *o)
{
  nl_cardinal (l, d, FORM_COUNT, o);
}

static void nl_time (const Lang *l, int h, int m, GString *o)
{
  nl_cardinal (l, h, FORM_COUNT, o);
  g_string_append (o, " uur");
  if (m) {
    g_string_append_c (o, ' ');
    nl_cardinal (l, m, FORM_COUNT, o);
  }
}

static void nl_money (const Lang *l, gint64 units, int cents, gboolean dollar, GString *o)
{
  if (units == 0 && cents) {
    nl_cardinal (l, cents, FORM_COUNT, o);
    g_string_append (o, " cent");
    return;
  }
  nl_cardinal (l, units, FORM_COUNT, o);
  g_string_append (o, dollar ? " dollar" : " euro");
  if (cents) {
    g_string_append_c (o, ' ');
    nl_cardinal (l, cents, FORM_COUNT, o);
  }
}

static const char *const nl_months[] = {"januari", "februari", "maart", "april", "mei", "juni", "juli", "augustus",
                                        "september", "oktober", "november", "december"};

/* ---- English: only times, the English voices read the rest ---- */

static const char *const en_units[] = {"zero", "one", "two", "three", "four", "five", "six", "seven", "eight",
                                       "nine", "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen",
                                       "sixteen", "seventeen", "eighteen", "nineteen"};
static const char *const en_tens[] = {"", "", "twenty", "thirty", "forty", "fifty"};

static void en_below_60 (int n, GString *o)
{
  if (n < 20)
    g_string_append (o, en_units[n]);
  else if (n % 10)
    g_string_append_printf (o, "%s-%s", en_tens[n / 10], en_units[n % 10]);
  else
    g_string_append (o, en_tens[n / 10]);
}

/* "seven thirty", "seven oh five", "seven o'clock", "nineteen hundred" */
static void en_time (const Lang *l, int h, int m, GString *o)
{
  en_below_60 (h, o);
  if (m >= 10) {
    g_string_append_c (o, ' ');
    en_below_60 (m, o);
  } else if (m) {
    g_string_append (o, " oh ");
    en_below_60 (m, o);
  } else
    g_string_append (o, h >= 1 && h <= 12 ? " o'clock" : " hundred");
}

/* ---- The languages ---- */

/* Common feminine nouns after a number: "eine Stunde", "vingt et une heures", "duas horas" */
static const char *const de_feminine[] = {"Stunde", "Minute", "Sekunde", "Woche", "Nacht", "Person", "Seite",
                                          "Nachricht", "Datei", "Frage", "Antwort", "Million", "Milliarde", "Stimme",
                                          "Zeile", "Runde", NULL};
static const char *const fr_feminine[] = {"heure", "heures", "minute", "minutes", "seconde", "secondes", "semaine",
                                          "semaines", "personne", "personnes", "fois", "page", "pages", "nuit", "nuits",
                                          "année", "années", NULL};
static const char *const es_feminine[] = {"hora", "horas", "persona", "personas", "semana", "semanas", "vez", "veces",
                                          "página", "páginas", "noche", "noches", NULL};
static const char *const it_feminine[] = {"ora", "ore", "persona", "persone", "settimana", "settimane", "volta",
                                          "volte", "pagina", "pagine", "notte", "notti", NULL};
static const char *const pt_feminine[] = {"hora", "horas", "pessoa", "pessoas", "semana", "semanas", "vez", "vezes",
                                          "página", "páginas", "noite", "noites", NULL};
/* Spanish, Italian and Portuguese nouns in -a are mostly feminine */
static const char *const es_fem_endings[] = {"a", "as", "ción", "ciones", "dad", "dades", NULL};
static const char *const it_fem_endings[] = {"a", "zione", NULL};
static const char *const pt_fem_endings[] = {"a", "as", "ção", "ções", "dade", "dades", NULL};
static const char *const es_not_fem[] = {"día", "días", "problema", "problemas", "mapa", "mapas", "programa",
                                         "programas", "sistema", "sistemas", "tema", "temas", "idioma", "idiomas",
                                         "planeta", "planetas", "clima", NULL};
static const char *const it_not_fem[] = {"problema", "programma", "sistema", "tema", "cinema", "clima", "pianeta",
                                         "papa", NULL};
static const char *const pt_not_fem[] = {"dia", "dias", "problema", "problemas", "mapa", "mapas", "programa",
                                         "programas", "sistema", "sistemas", "tema", "temas", "idioma", "idiomas",
                                         "planeta", "planetas", "clima", NULL};

static const Lang languages[] = {
  {"de", FALSE, de_cardinal, de_year, de_day, de_time, de_money, "Komma", "minus", "bis", "Prozent", FORM_MASC,
   "Grad", "Grad", de_months, " ", "Uhr", TRUE, de_feminine, NULL, NULL, NOUN_CAPITAL},
  {"fr", FALSE, fr_cardinal, NULL, fr_day, fr_time, fr_money, "virgule", "moins", "à", "pour cent", FORM_MASC,
   "degré", "degrés", fr_months, " ", NULL, TRUE, fr_feminine, NULL, NULL, NOUN_NONE},
  {"es", FALSE, es_cardinal, NULL, es_day, es_time, es_money, "coma", "menos", "a", "por ciento", FORM_COUNT,
   "grado", "grados", es_months, " de ", NULL, TRUE, es_feminine, es_fem_endings, es_not_fem, NOUN_ANY},
  {"it", FALSE, it_cardinal, NULL, it_day, it_time, it_money, "virgola", "meno", "a", "per cento", FORM_COUNT,
   "grado", "gradi", it_months, " ", NULL, TRUE, it_feminine, it_fem_endings, it_not_fem, NOUN_ANY},
  {"pt", FALSE, pt_cardinal, NULL, pt_day, pt_time, pt_money, "vírgula", "menos", "a", "por cento", FORM_MASC,
   "grau", "graus", pt_months, " de ", NULL, TRUE, pt_feminine, pt_fem_endings, pt_not_fem, NOUN_ANY},
  {"pt", TRUE, pt_cardinal, NULL, pt_day, pt_time, pt_money, "vírgula", "menos", "a", "por cento", FORM_MASC,
   "grau", "graus", pt_months, " de ", NULL, TRUE, pt_feminine, pt_fem_endings, pt_not_fem, NOUN_ANY},
  {"nl", FALSE, nl_cardinal, nl_year, nl_day, nl_time, nl_money, "komma", "min", "tot", "procent", FORM_COUNT,
   "graad", "graden", nl_months, " ", "uur", TRUE, NULL, NULL, NULL, NOUN_NONE},
};

static const Lang english = {"en", FALSE, NULL, NULL, NULL, en_time, NULL, NULL, NULL, NULL, NULL, FORM_COUNT,
                             NULL, NULL, NULL, NULL, NULL, FALSE, NULL, NULL, NULL, NOUN_NONE};

static const Lang *lang_for (const char *language, const char *locale)
{
  if (!language)
    return NULL;
  if (!strcmp (language, "en"))
    return &english;
  gboolean portugal = locale && g_str_has_prefix (locale, "pt_PT");
  for (guint i = 0; i < G_N_ELEMENTS (languages); i++)
    if (!strcmp (languages[i].code, language) && languages[i].variant == portugal)
      return &languages[i];
  return NULL;
}

/* ---- Reading the text ---- */

/* @min..@max ASCII digits at @p: their value, *@end behind them; FALSE if there are fewer or more */
static gboolean read_digits (const char *p, int min, int max, gint64 *value, const char **end)
{
  int n = 0;
  gint64 v = 0;
  while (g_ascii_isdigit (p[n]) && n <= max) {
    v = v * 10 + (p[n] - '0');
    n++;
  }
  if (n < min || n > max)
    return FALSE;
  *value = v;
  *end = p + n;
  return TRUE;
}

static gboolean is_word_char (const char *p)
{
  return *p && (g_ascii_isalnum (*p) || ((guchar) *p >= 0x80 && g_unichar_isalnum (g_utf8_get_char (p))));
}

/* @word at @p, as a whole word (case ignored for ASCII); *@end behind it */
static gboolean word_at (const char *p, const char *word, const char **end)
{
  gsize n = strlen (word);
  if (g_ascii_strncasecmp (p, word, n) || is_word_char (p + n))
    return FALSE;
  *end = p + n;
  return TRUE;
}

/* One space (ASCII, no-break or narrow no-break) at @p: its length, else 0 */
static int space_at (const char *p)
{
  if (*p == ' ')
    return 1;
  if ((guchar) p[0] == 0xC2 && (guchar) p[1] == 0xA0)
    return 2;
  if ((guchar) p[0] == 0xE2 && (guchar) p[1] == 0x80 && (guchar) p[2] == 0xAF)
    return 3;
  return 0;
}

/* Writes @words, with a space between them and a word that touches them ("A4", "3D") */
static void put_words (GString *o, const char *words, const char *next)
{
  if (o->len && is_word_char (g_utf8_find_prev_char (o->str, o->str + o->len)))
    g_string_append_c (o, ' ');
  g_string_append (o, words);
  if (next && is_word_char (next))
    g_string_append_c (o, ' ');
}

/* The digits between @p and @end, one by one; separators between them are left out */
static void digit_by_digit (const Lang *l, const char *p, const char *end, GString *o)
{
  gboolean first = TRUE;
  for (const char *q = p; q < end; q++) {
    if (!g_ascii_isdigit (*q))
      continue;
    if (!first)
      g_string_append_c (o, ' ');
    first = FALSE;
    cardinal (l, *q - '0', FORM_COUNT, o);
  }
}

/* Words after a number that are no noun in the languages that take any other word for one */
static const char *const not_nouns[] = {"y", "o", "u", "e", "a", "de", "del", "en", "por", "entre", "hasta", "más",
                                        "menos", "di", "da", "in", "per", "con", "al", "x", "em", "para", "ou", "com",
                                        "do", "no", "na", "mais", NULL};

/* @list holds the word of @n bytes at @w (ASCII case ignored) */
static gboolean word_in (const char *const *list, const char *w, gsize n)
{
  for (const char *const *x = list; x && *x; x++)
    if (strlen (*x) == n && !g_ascii_strncasecmp (w, *x, n))
      return TRUE;
  return FALSE;
}

/* The form of a number before the word behind @next: "ein Haus", "eine Stunde", "veintiún años" */
static Form noun_form (const Lang *l, const char *next)
{
  int sp = space_at (next);
  const char *w = next + sp, *e = w;
  if (!sp || !is_word_char (w) || g_ascii_isdigit (*w))
    return FORM_COUNT;
  while (is_word_char (e))
    e = g_utf8_next_char (e);
  gsize n = e - w;
  if (l->nouns == NOUN_ANY && word_in (not_nouns, w, n))
    return FORM_COUNT;
  if (word_in (l->feminine, w, n))
    return FORM_FEM;
  if (l->fem_endings && !word_in (l->not_fem, w, n))
    for (const char *const *x = l->fem_endings; *x; x++) {
      gsize k = strlen (*x);
      if (n > k && !strncmp (e - k, *x, k))
        return FORM_FEM;
    }
  if (l->nouns == NOUN_CAPITAL)
    return g_unichar_isupper (g_utf8_get_char (w)) ? FORM_MASC : FORM_COUNT;
  return l->nouns == NOUN_ANY ? FORM_MASC : FORM_COUNT;
}

/* H:MM, and per language H.MM Uhr, HhMM / Hh; the word "Uhr" or "uur" after it is taken along */
static const char *try_time (const Lang *l, const char *p, GString *o)
{
  gint64 h, m = 0;
  const char *q, *e;
  if (!read_digits (p, 1, 2, &h, &q) || h > 23)
    return NULL;
  gboolean ok = FALSE;
  if (*q == ':' && read_digits (q + 1, 2, 2, &m, &e) && m < 60)
    ok = TRUE;
  else if (l->hour_word && *q == '.' && read_digits (q + 1, 2, 2, &m, &e) && m < 60) {
    const char *w;
    int sp = space_at (e);
    ok = sp && word_at (e + sp, l->hour_word, &w);
  } else if (!strcmp (l->code, "fr") && *q == 'h') {
    if (!read_digits (q + 1, 2, 2, &m, &e))
      e = q + 1;
    ok = m < 60 && !is_word_char (e);
  }
  if (!ok || g_ascii_isdigit (*e))
    return NULL;
  if (l->hour_word) {
    const char *w;
    int sp = space_at (e);
    if (sp && word_at (e + sp, l->hour_word, &w))
      e = w;
  }
  g_autoptr (GString) words = g_string_new (NULL);
  l->time (l, (int) h, (int) m, words);
  put_words (o, words->str, e);
  return e;
}

static void put_date (const Lang *l, int d, int mon, gint64 y, const char *next, GString *o)
{
  g_autoptr (GString) w = g_string_new (NULL);
  l->day (l, d, w);
  g_string_append_printf (w, "%s%s", l->date_join, l->months[mon - 1]);
  if (y) {
    g_string_append (w, l->date_join);
    if (l->year)
      l->year (l, y, w);
    else
      cardinal (l, y, FORM_COUNT, w);
  }
  put_words (o, w->str, next);
}

/* D.M., D.M.YYYY, D/M/YYYY, D-M-YYYY, YYYY-MM-DD; and the German "24. Dezember" (the day alone) */
static const char *try_date (const Lang *l, const char *p, GString *o)
{
  gint64 a, b, c = 0;
  const char *q, *r, *e;
  if (!l->dates)
    return NULL;
  /* ISO */
  if (read_digits (p, 4, 4, &a, &q) && *q == '-' && read_digits (q + 1, 2, 2, &b, &r) && *r == '-' &&
      read_digits (r + 1, 2, 2, &c, &e) && !g_ascii_isdigit (*e) && b >= 1 && b <= 12 && c >= 1 && c <= 31) {
    put_date (l, (int) c, (int) b, a, e, o);
    return e;
  }
  if (!read_digits (p, 1, 2, &a, &q) || a < 1 || a > 31)
    return NULL;
  char sep = *q;
  /* D-M-YYYY only with its year: "10-12" is a range */
  if ((sep == '.' || sep == '/' || sep == '-') && read_digits (q + 1, 1, 2, &b, &r) && b >= 1 && b <= 12 &&
      *r == sep) {
    if (read_digits (r + 1, 4, 4, &c, &e) && !g_ascii_isdigit (*e)) {
      put_date (l, (int) a, (int) b, c, e, o);
      return e;
    }
    /* "24.12." without a year, but not "24/12/" */
    if (sep == '.' && !g_ascii_isdigit (r[1])) {
      put_date (l, (int) a, (int) b, 0, r + 1, o);
      return r + 1;
    }
  }
  /* "24. Dezember" */
  int sp;
  if (!strcmp (l->code, "de") && sep == '.' && (sp = space_at (q + 1))) {
    for (int i = 0; i < 12; i++) {
      gsize n = strlen (l->months[i]);
      if (!strncmp (q + 1 + sp, l->months[i], n) && !is_word_char (q + 1 + sp + n)) {
        g_autoptr (GString) w = g_string_new (NULL);
        l->day (l, (int) a, w);
        put_words (o, w->str, NULL);
        return q + 1; /* the space and the month follow as written */
      }
    }
  }
  return NULL;
}

typedef struct {
  gint64 units;
  const char *frac;      /* digits after the decimal mark, NULL if none */
  int frac_len;
  gboolean digits;       /* read digit by digit */
  gboolean plain;        /* no separators, no decimals */
  const char *start, *end;
} Number;

/* A number with thousands separators and a decimal part ("1.234,5", "1 234,5", "3.5") */
static gboolean read_number (const Lang *l, const char *p, Number *n)
{
  const char *q;
  gint64 v;
  memset (n, 0, sizeof *n);
  n->start = p;
  if (!read_digits (p, 1, 18, &v, &q))
    return FALSE;
  int len = q - p;
  n->plain = TRUE;
  /* Groups of three behind a "." or a space; not when the group is followed by more digits */
  for (;;) {
    int sp = space_at (q);
    int sep = *q == '.' ? 1 : sp;
    gint64 g;
    const char *e;
    if (!sep || len > 3 || !read_digits (q + sep, 3, 3, &g, &e) || g_ascii_isdigit (*e))
      break;
    /* A space between groups only in French, where it is the thousands separator; no group
     * that would make the number too large to say */
    if ((sp && strcmp (l->code, "fr")) || v * 1000 + g > MAX_NUMBER)
      break;
    v = v * 1000 + g;
    q = e;
    n->plain = FALSE;
  }
  n->units = v;
  /* The decimal part: ",5" (or "." when it is no group of three) */
  if ((*q == ',' || *q == '.') && g_ascii_isdigit (q[1])) {
    const char *e = q + 1;
    while (g_ascii_isdigit (*e))
      e++;
    n->frac = q + 1;
    n->frac_len = e - n->frac;
    n->plain = FALSE;
    q = e;
  }
  n->end = q;
  n->digits = v > MAX_NUMBER || (n->plain && (len >= 10 || (len > 1 && *p == '0')));
  return TRUE;
}

static void put_number (const Lang *l, const Number *n, Form f, GString *o)
{
  if (n->digits) {
    digit_by_digit (l, n->start, n->end, o);
    return;
  }
  cardinal (l, n->units, n->frac ? FORM_COUNT : f, o);
  if (n->frac) {
    g_string_append_printf (o, " %s ", l->comma);
    if (n->frac_len <= 2 && n->frac[0] != '0') {
      gint64 v = 0;
      const char *e;
      read_digits (n->frac, 1, 2, &v, &e);
      cardinal (l, v, FORM_COUNT, o);
    } else
      digit_by_digit (l, n->frac, n->frac + n->frac_len, o);
  }
}

/* The currency at @p: '€' or '$' (and the words euro, euros, EUR after a number) */
static gboolean currency_at (const char *p, gboolean after, gboolean *dollar, const char **end)
{
  if (!strncmp (p, "€", strlen ("€"))) {
    *dollar = FALSE;
    *end = p + strlen ("€");
    return TRUE;
  }
  if (*p == '$') {
    *dollar = TRUE;
    *end = p + 1;
    return TRUE;
  }
  if (after && (word_at (p, "euros", end) || word_at (p, "euro", end) || word_at (p, "EUR", end))) {
    *dollar = FALSE;
    return TRUE;
  }
  return FALSE;
}

/* Cents of a decimal part: ",9" is ninety cents; NULL-safe; -1 if it is no price */
static int cents_of (const Number *n)
{
  if (!n->frac)
    return 0;
  if (n->digits || n->frac_len > 2)
    return -1;
  return (n->frac[0] - '0') * 10 + (n->frac_len == 2 ? n->frac[1] - '0' : 0);
}

static const char *try_number (const Lang *l, const char *p, gboolean negative, GString *o)
{
  Number n;
  gboolean dollar;
  const char *e, *cur;
  /* A currency in front: "€ 5", "$5" */
  if (currency_at (p, FALSE, &dollar, &cur)) {
    const char *q = cur + space_at (cur);
    if (!read_number (l, q, &n) || cents_of (&n) < 0)
      return NULL;
    g_autoptr (GString) w = g_string_new (NULL);
    l->money (l, n.units, cents_of (&n), dollar, w);
    put_words (o, w->str, n.end);
    return n.end;
  }
  if (!read_number (l, p, &n))
    return NULL;
  e = n.end;
  g_autoptr (GString) w = g_string_new (NULL);
  if (negative)
    g_string_append_printf (w, "%s ", l->minus);
  int sp = space_at (e);
  if (!n.digits && cents_of (&n) >= 0 && currency_at (e + sp, TRUE, &dollar, &cur)) {
    l->money (l, n.units, cents_of (&n), dollar, w);
    e = cur;
  } else if (!n.digits && e[sp] == '%') {
    put_number (l, &n, l->percent_form, w);
    g_string_append_printf (w, " %s", l->percent);
    e += sp + 1;
  } else if (!n.digits && !strncmp (e + sp, "°", strlen ("°"))) {
    put_number (l, &n, FORM_MASC, w);
    gboolean one = n.units == 1 && !n.frac;
    g_string_append_printf (w, " %s", one ? l->degree : l->degrees);
    e += sp + strlen ("°");
    if (*e == 'C' && !is_word_char (e + 1)) {
      g_string_append (w, " Celsius");
      e++;
    }
  } else if (n.plain && !negative && l->year && n.end - n.start == 4 && n.units >= 1100 && n.units <= 1999) {
    l->year (l, n.units, w);
  } else {
    /* A range: "10-15", "10–15"; both numbers agree with the noun after it */
    const char *dash = NULL;
    if (*e == '-')
      dash = e + 1;
    else if (!strncmp (e, "–", strlen ("–")))
      dash = e + strlen ("–");
    Number to;
    gboolean range = dash && !n.digits && !n.frac && read_number (l, dash, &to) && !to.digits && !to.frac;
    Form f = noun_form (l, range ? to.end : e);
    put_number (l, &n, f, w);
    if (range) {
      g_string_append_printf (w, " %s ", l->to);
      put_number (l, &to, f, w);
      e = to.end;
    }
  }
  put_words (o, w->str, e);
  return e;
}

static gboolean minus_at (const char *p, int *len)
{
  if (*p == '-')
    *len = 1;
  else if (!strncmp (p, "−", strlen ("−")))
    *len = strlen ("−");
  else
    return FALSE;
  return g_ascii_isdigit (p[*len]);
}

char *numbers_spell (const char *text, const char *language, const char *locale)
{
  const Lang *l = lang_for (language, locale);
  if (!text || !l)
    return g_strdup (text);
  GString *o = g_string_sized_new (strlen (text) + 16);
  const char *p = text;
  while (*p) {
    const char *e = NULL;
    int mlen = 0;
    /* A minus sign only at the start of a word: "-5", not "10-5" */
    gboolean at_start = p == text || g_ascii_isspace (p[-1]) || p[-1] == '(';
    if (g_ascii_isdigit (*p) && (p == text || !g_ascii_isdigit (p[-1]))) {
      e = try_time (l, p, o);
      if (!e)
        e = try_date (l, p, o);
      if (!e && l != &english)
        e = try_number (l, p, FALSE, o);
    } else if (l != &english && at_start && minus_at (p, &mlen)) {
      e = try_number (l, p + mlen, TRUE, o);
    } else if (l != &english && (*p == '$' || !strncmp (p, "€", strlen ("€")))) {
      e = try_number (l, p, FALSE, o);
    }
    if (e) {
      p = e;
      continue;
    }
    /* Copy one character, or all digits of a number no rule took */
    const char *next = g_utf8_next_char (p);
    if (g_ascii_isdigit (*p))
      while (g_ascii_isdigit (*next))
        next++;
    g_string_append_len (o, p, next - p);
    p = next;
  }
  return g_string_free (o, FALSE);
}
