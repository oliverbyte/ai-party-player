"""The DJ rules: what they mean, how they are stored and what they decide.

Every piece of logic the host can influence is one rule in an ordered list. Limits always
apply. In the other groups the order counts: the topmost rule decides, the next one only where
the first leaves a tie. The planner reads the list anew for every decision.
"""

import json
import secrets
import time
from itertools import groupby
from collections.abc import Callable
from pathlib import Path

from music import ROOT, UserError

RULES_FILE = ROOT / "rules.json"

GENRE_NAMES = {
    "pop": "Pop", "disco": "Disco", "soul": "Soul & Funk", "rnb": "R&B", "hiphop": "Hip-Hop",
    "house": "Dance & House", "eurodance": "Eurodance", "techno": "Techno & Trance",
    "edm": "EDM", "dnb": "Drum & Bass",
    "latin": "Latin & Reggaeton", "reggae": "Reggae & Dancehall", "rock": "Rock",
    "indie": "Indie & Alternative", "punk": "Punk & Ska", "metal": "Metal",
    "ndw": "Neue Deutsche Welle", "schlager": "Schlager", "discofox": "Discofox", "ballermann": "Ballermann & Karneval", "folk": "Volksmusik & Wiesn",
    "country": "Country", "world": "Balkan & Weltmusik", "swing": "Swing & Rock’n’Roll",
    "ballroom": "Walzer & Standardtänze", "ballad": "Balladen & Kuschelrock",
    "easy": "Easy Listening & Lounge", "dinner": "Jazz & Dinner", "classic": "Klassik",
    "film": "Musical & Filmmusik", "kids": "Kinderdisco", "other": "Sonstiges",
}  # fmt: skip
GENRES = {
    "pop": "Pop of any decade and in any language: synth pop, Italo disco, Deutschpop, boy and girl groups, radio hits",
    "disco": "Disco of the seventies and today, including ABBA",
    "soul": "Soul, Funk, Motown",
    "rnb": "Contemporary R&B",
    "hiphop": "Hip-Hop, Rap",
    "house": "House, deep house, melodic house and other dance pop from the radio, for example Robin Schulz, Felix Jaehn or Stardust",
    "eurodance": "Eurodance and dance pop of the nineties, happy hardcore, for example Scooter or Snap!",
    "techno": "Techno, Trance, Hardstyle",
    "edm": "EDM since about 2008: big room, electro house, progressive house, dubstep, festival anthems with a big drop, for example Avicii, Martin Garrix, David Guetta or Swedish House Mafia",
    "dnb": "Only songs with fast broken Drum & Bass beats at 160 to 180 BPM, also Jungle and Liquid, for example Nobody to Love by Sigma, Hot Right Now by DJ Fresh, Watercolour by Pendulum or Feel the Love by Rudimental. Slower songs of these artists are pop or edm",
    "latin": "Latin, Reggaeton, Salsa, Bachata, Merengue",
    "reggae": "Reggae, Dancehall, Afrobeats",
    "rock": "Rock, Beat, Hard Rock in any language, also Deutschrock",
    "indie": "Indie, Alternative, Britpop, New Wave guitar bands",
    "punk": "Punk, Pop Punk, Ska",
    "metal": "Metal",
    "ndw": "Neue Deutsche Welle: German new wave and pop of about 1979 to 1985, for example Nena, Falco, Trio, Hubert Kah, Markus, Peter Schilling, Extrabreit or Joachim Witt",
    "schlager": "",
    "discofox": "Discofox: songs couples dance the Discofox to, with a steady beat of 110 to 135 BPM. Only recordings made as fox mixes or by typical fox acts such as Fantasy, Michael Wendler or Die Flippers belong here, all others to pop, disco or schlager",
    "ballermann": "",
    "folk": "",
    "country": "Country, Line Dance, Bluegrass, Folk Pop",
    "world": "Balkan beats, Turkish, Greek, Oriental, Klezmer, Irish and other traditional dance music, for example Shantel, Goran Bregović, Tarkan or Dropkick Murphys",
    "swing": "Swing, electro swing, rock'n'roll, rockabilly, twist, boogie",
    "ballroom": "Waltz, Viennese waltz, tango, foxtrot, cha-cha and rumba for ballroom dancing, for example The Blue Danube, Moon River, Sway or The Last Waltz",
    "ballad": "All slow love songs and slow ballads, whatever their style, for dancing closely, for example Perfect or Angels",
    "easy": "Easy Listening: relaxed, well-known, soft songs, lounge, chillout",
    "dinner": "Dinner background: quiet jazz, bossa nova, piano, no dance music",
    "classic": "Classical music and quiet modern piano pieces, for example Canon in D, Ave Maria, Air or Ludovico Einaudi",
    "film": "Songs from musicals, films and series, for example Grease, Dirty Dancing, Mamma Mia or Disney",
    "kids": "Songs children sing and dance to, for example by Volker Rosin, Rolf Zuckowski, Simone Sommerland or Baby Shark",
    "other": "anything else",
}
# The Auto-DJ plays these only if the phase asks for them or guests like them. Wishes always work.
NICHE = {"folk", "country", "world", "ballroom", "ballad", "classic", "film", "kids", "dnb"}
# What to search for at Apple when the model runs out of ideas, since it knows these genres badly.
SEARCHES = {
    "folk": ["Ein Prosit der Gemütlichkeit", "Kastelruther Spatzen", "Zillertaler Schürzenjäger"],
    "country": ["Johnny Cash", "Shania Twain", "John Denver"],
    "world": ["Shantel Disko Partizani", "Tarkan", "Goran Bregović"],
    "ballroom": ["André Rieu Walzer", "Sway Dean Martin", "Moon River"],
    "ballad": ["Ed Sheeran Perfect", "Robbie Williams Angels", "Bryan Adams Heaven"],
    "classic": ["Pachelbel Canon in D", "Ave Maria Schubert", "Ludovico Einaudi"],
    "film": ["Grease", "Dirty Dancing", "Mamma Mia Movie"],
    "ndw": [
        "Nena 99 Luftballons", "Falco Der Kommissar", "Peter Schilling Major Tom", "Hubert Kah Sternenhimmel", "Markus Ich will Spaß",
        "Trio Da Da Da", "Joachim Witt Goldener Reiter", "Extrabreit Hurra hurra die Schule brennt", "Spider Murphy Gang Skandal im Sperrbezirk",
        "Geier Sturzflug Bruttosozialprodukt", "Fräulein Menke Hohe Berge", "UKW Sommersprossen",
    ],
    "discofox": [
        "Fantasy Ein weißes Boot", "Michael Wendler Sie liebt den DJ", "Wolfgang Petry Wahnsinn", "Andrea Berg Du hast mich tausendmal belogen",
        "Helene Fischer Phänomen", "Maite Kelly Warum hast du nicht nein gesagt", "Vanessa Mai Wolke 7", "Beatrice Egli Mein Herz", "Discofox Hits",
    ],
    "dnb": ["Sigma Nobody to Love", "DJ Fresh Hot Right Now", "Rudimental Feel the Love", "Pendulum Watercolour", "Chase & Status Baddadan", "Sub Focus", "Wilkinson Afterglow"],
    "kids": ["Volker Rosin", "Simone Sommerland", "Detlev Jöcker"],
}  # fmt: skip
# Songs sorted as one of these also fit the special genre.
NEAR = {"ballroom": {"swing"}, "classic": {"easy", "dinner"}, "folk": {"schlager"}, "discofox": {"schlager"}}
# A dance rather than a style: songs of these genres fit as well if the model names them for it, and if the tempo is right.
DANCED_TO = {"discofox": {"pop", "disco", "eurodance", "ndw", "ballermann", "house"}}
DANCE_TEMPO = {"discofox": (108, 138)}
# Decades and German hits used to be genres. Stored parties and rules may still name them.
LEGACY = {"pop80s": "pop", "pop90s": "pop", "oldies": "swing", "german": "pop"}
# When a song was first released, a property of its own next to the genre. "" = the Auto-DJ decides
DECADES = {
    "": "Automatisch", "1950": "50er", "1960": "60er", "1970": "70er", "1980": "80er",
    "1990": "90er", "2000": "2000er", "2010": "2010er", "2020": "2020er",
}  # fmt: skip
# What the lyrics are sung in: name, and what it means for the model. "" = any
LANGUAGES = {
    "": ("Automatisch", ""),
    "de": ("Deutsch", "in German"),
    "en": ("Englisch", "in English"),
    "int": ("International", "neither in German nor in English, but for example in Spanish, Italian or French"),
}
LANGUAGE_NAMES = {
    "de": "Deutsch", "en": "Englisch", "es": "Spanisch", "fr": "Französisch", "it": "Italienisch",
    "pt": "Portugiesisch", "nl": "Niederländisch", "tr": "Türkisch", "pl": "Polnisch",
    "ru": "Russisch", "sv": "Schwedisch", "da": "Dänisch", "el": "Griechisch", "ko": "Koreanisch",
    "ja": "Japanisch", "la": "Latein", "ar": "Arabisch", "ro": "Rumänisch", "hr": "Kroatisch",
    "sr": "Serbisch", "none": "Instrumental",
}  # fmt: skip
GERMAN_SPEAKING = {"DE", "AT", "CH"}
COUNTRIES = {
    "DE": ("Deutschland", "Germany"),
    "AT": ("Österreich", "Austria"),
    "CH": ("Schweiz", "Switzerland"),
    "BE": ("Belgien", "Belgium"),
    "BR": ("Brasilien", "Brazil"),
    "DK": ("Dänemark", "Denmark"),
    "FI": ("Finnland", "Finland"),
    "FR": ("Frankreich", "France"),
    "GR": ("Griechenland", "Greece"),
    "GB": ("Großbritannien", "the United Kingdom"),
    "IE": ("Irland", "Ireland"),
    "IT": ("Italien", "Italy"),
    "HR": ("Kroatien", "Croatia"),
    "LU": ("Luxemburg", "Luxembourg"),
    "NL": ("Niederlande", "the Netherlands"),
    "NO": ("Norwegen", "Norway"),
    "PL": ("Polen", "Poland"),
    "PT": ("Portugal", "Portugal"),
    "RO": ("Rumänien", "Romania"),
    "SE": ("Schweden", "Sweden"),
    "ES": ("Spanien", "Spain"),
    "CZ": ("Tschechien", "the Czech Republic"),
    "TR": ("Türkei", "Turkey"),
    "HU": ("Ungarn", "Hungary"),
    "US": ("USA", "the United States"),
}
# Three genres mean something else in every country: name and description for the model.
LOCAL = {
    "DE": {
        "schlager": ("Schlager", "Classic and modern Schlager, Discofox, for example Helene Fischer or Roland Kaiser"),
        "ballermann": ("Ballermann & Karneval", "Ballermann, Malle hits, carnival and Kölsch hits, silly and quirky party Schlager"),
        "folk": ("Volksmusik & Wiesn", "Volksmusik, brass band and Oktoberfest songs"),
    },
    "AT": {
        "schlager": ("Schlager", "Schlager and Volks-Rock'n'Roll, for example Andreas Gabalier or Helene Fischer"),
        "folk": ("Volksmusik", "Traditional Austrian Volksmusik, brass band and Oktoberfest songs"),
        "ballermann": ("Après-Ski", "Après-ski and Ballermann hits, silly and quirky party Schlager"),
    },
    "CH": {
        "schlager": ("Schlager", "Schlager popular in Switzerland, for example Beatrice Egli or DJ Ötzi"),
        "folk": ("Volksmusik & Ländler", "Swiss Volksmusik, Ländler and yodelling"),
        "ballermann": ("Après-Ski", "Après-ski and Ballermann hits, silly and quirky party Schlager"),
    },
}  # fmt: skip


def set_country(code: str):
    """Give the genres the names and meanings they have in the country of the party."""
    name, english = COUNTRIES[code]
    local = LOCAL.get(code) or {
        "folk": ("Folklore", f"Traditional folk music from {english}"),
        "schlager": ("Volkstümliche Tanzhits", f"Folk-pop songs people in {english} dance and sing to at family parties"),
        "ballermann": ("Schräge Partyhits", f"Silly, quirky novelty and party hits popular in {english}"),
    }  # fmt: skip
    for genre, (label, about) in local.items():
        GENRE_NAMES[genre], GENRES[genre] = label, about


set_country("DE")
RELATED = [
    {"rock", "metal"}, {"rock", "indie"}, {"rock", "punk"}, {"metal", "indie"}, {"punk", "metal"}, {"punk", "indie"},
    {"house", "techno"}, {"house", "eurodance"}, {"eurodance", "techno"},
    {"edm", "house"}, {"edm", "techno"}, {"edm", "eurodance"}, {"edm", "dnb"}, {"dnb", "techno"}, {"dnb", "house"}, {"dnb", "eurodance"},
    {"disco", "soul"}, {"soul", "rnb"}, {"disco", "rnb"}, {"rnb", "hiphop"}, {"latin", "reggae"},
    {"schlager", "ballermann"}, {"schlager", "folk"}, {"ballermann", "folk"},
    {"discofox", "schlager"}, {"discofox", "ballermann"}, {"discofox", "disco"},
    {"swing", "ballroom"}, {"dinner", "easy"}, {"dinner", "classic"}, {"easy", "ballad"}, {"swing", "easy"},
]  # fmt: skip
CALM = {"dinner", "easy", "classic", "ballad", "ballroom"}
HARSH = [
    {loud, g} for loud in ("metal", "techno", "punk", "hiphop", "ballermann", "eurodance", "edm", "dnb") for g in CALM
] + [
    {"metal", g} for g in ("schlager", "swing", "rnb", "soul", "latin", "reggae", "disco", "pop", "kids", "folk")
] + [
    {hard, g} for hard in ("techno", "dnb") for g in ("swing", "rnb", "soul", "schlager", "country", "kids", "folk")
] + [{"dinner", g} for g in ("schlager", "house", "rock")] + [
    {"classic", g} for g in ("schlager", "house", "rock", "disco", "latin")
] + [
    {"hiphop", g} for g in ("schlager", "folk", "ballermann", "kids")
] + [
    {"discofox", g} for g in ("metal", "techno", "dnb", "hiphop", "punk")
] + [{"ballermann", "rnb"}, {"ballermann", "soul"}, {"edm", "swing"}, {"edm", "folk"}, {"edm", "country"}]  # fmt: skip

# Genres in one group draw the same people to the dance floor.
CROWDS = [
    {"schlager", "ballermann", "folk"}, {"schlager", "disco", "swing"}, {"schlager", "ballermann", "disco"}, {"schlager", "ballermann", "eurodance"},
    {"pop", "disco", "soul", "rnb", "latin", "film"}, {"pop", "house", "eurodance", "latin", "disco"},
    {"pop", "hiphop", "rnb", "latin", "reggae", "house"}, {"house", "eurodance", "techno", "edm", "dnb"},
    {"rock", "indie", "punk", "metal"}, {"pop", "rock", "indie"}, {"rock", "country", "swing"},
    {"soul", "swing", "disco"}, {"world", "latin", "reggae"}, {"world", "pop"}, {"world", "folk"},
    # Similar genres do not follow each other, so pop has to lead to these and away from them.
    {"discofox", "pop", "latin"}, {"discofox", "schlager", "folk", "swing"}, {"discofox", "ndw", "eurodance"}, {"discofox", "rock"},
    {"ndw", "pop", "disco"}, {"ndw", "schlager", "ballermann"}, {"ndw", "rock"}, {"ndw", "eurodance"},
    {"pop", "metal"}, {"pop", "punk"}, {"pop", "techno"}, {"pop", "edm", "hiphop", "latin"}, {"pop", "dnb", "hiphop"},
    {"country", "folk"}, {"country", "pop"}, {"kids", "film", "pop"}, {"kids", "disco"},
]  # fmt: skip
HOMELY = {"schlager", "ballermann", "folk"}  # follow pop only if it is sung in the local language

COUPLES = (
    "Couples dance the Discofox together. Danceable Schlager and Discofox songs with a steady beat, from the classics to the hits of today, "
    "for example by Wolfgang Petry, Andrea Berg, Helene Fischer, Fantasy or Michael Wendler. Every such song is a couple dance and suits."
)
# Elsewhere couples dance to other music.
COUPLES_ABROAD = (
    "Time for dancing in couples. Only songs suited to swing, jive, rock'n'roll, cha-cha, rumba, waltz or the couple dances usual in the country.",
    ["swing", "ballroom", "latin", "disco", "pop", "schlager"],
)

# The host sets the phase live. key: name, what it means for the model, its genres (none = all)
PHASES = {
    "": ("Automatisch", "", []),
    "arrival": ("Ankunft der Gäste", "Guests arrive and chat. Modern, relaxed feel-good songs in the background.", ["easy", "pop", "soul", "rnb", "latin", "disco", "house", "indie"]),
    "ceremony": ("Zeremonie", "A wedding ceremony or another solemn moment. Touching, festive, quiet pieces.", ["classic", "ballad", "easy", "film"]),
    "reception": ("Sektempfang", "Drinks and congratulations, standing and chatting. Light, stylish, good-humoured.", ["easy", "dinner", "soul", "swing", "latin", "pop"]),
    "coffee": ("Kaffee & Kuchen", "Coffee and cake in the afternoon. Light, friendly music that allows conversation.", ["easy", "dinner", "swing", "soul", "pop"]),
    "dinner": ("Essen", "Dinner. Restrained music that allows conversation, nobody dances.", ["dinner", "easy", "soul", "classic"]),
    "programme": ("Reden & Programm", "Speeches, games and performances. Very quiet, unobtrusive music in the breaks, best without vocals.", ["dinner", "easy", "classic"]),
    "entrance": ("Einzug & Torte", "A grand entrance, the cake or the opening of the buffet. Uplifting, festive songs everyone recognises.", ["pop", "soul", "disco", "film", "rock"]),
    "kids": ("Kinderdisco", "The children dance. Well-known children's songs, songs with movements and clean, happy pop.", ["kids", "film", "pop", "disco"]),
    "honour": ("Ehrentanz", "The dance of honour or first dance. Romantic, well-known songs for a slow dance or waltz.", ["ballad", "ballroom", "easy", "pop", "soul"]),
    "warmup": ("Aufwärmen", "The dance floor opens. Modern feel-good songs that everyone knows, moderate tempo.", ["pop", "discofox", "ndw", "disco", "soul", "latin", "house", "rnb", "swing", "reggae"]),
    "couples": ("Paartanz", COUPLES, ["discofox", "schlager"]),
    "party": ("Party 100 %", "Peak time. Full energy, the biggest hits, everybody dances and sings along.", [g for g in GENRE_NAMES if g not in CALM | {"kids"}]),
    "singalong": ("Mitsingen", "Everybody sings along. Only anthems whose refrain all guests know by heart.", ["pop", "ndw", "rock", "schlager", "ballermann", "disco", "folk", "film"]),
    "slow": ("Engtanz", "Slow dancing. Romantic ballads everyone knows.", ["ballad", "soul", "rnb"]),
    "moment": ("Großer Moment", "A shared highlight such as midnight, the turn of the year or congratulations. Anthems to hug and sing along to that suit the occasion.", ["pop", "disco", "rock", "ballroom"]),
    "breather": ("Verschnaufpause", "A short break for the dancers. Calmer, well-known songs with a good mood.", ["easy", "soul", "rnb", "pop", "reggae", "indie"]),
    "night": ("Späte Stunde", "Late at night with those who are still up. Wild, quirky, loud, anything that makes them freak out.", ["ballermann", "techno", "edm", "dnb", "eurodance", "metal", "punk", "rock", "schlager", "ndw", "hiphop"]),
    "last": ("Rausschmeißer", "The last songs of the night. Emotional sing-along classics and well-known closing songs.", ["rock", "schlager", "pop", "disco", "ballad"]),
    "outro": ("Ausklang", "The dancing is over, guests say goodbye and tidy up. Calm, warm, relaxed songs.", ["easy", "ballad", "soul", "indie", "dinner"]),
}  # fmt: skip
NOT_DANCED = {"dinner", "easy", "classic", "other"}  # not offered when guests say what they dance to
QUIET_PHASES = {
    "arrival", "ceremony", "reception", "coffee", "dinner", "programme", "honour", "slow", "breather", "outro",
}  # fmt: skip
# Genres of an older generation, and up to which year of birth people usually ask for them.
DATED = {"ballroom": 1960, "swing": 1965, "folk": 1970}
# When well-known songs of a genre came out, if not in every decade: from and to.
GENRE_ERAS = {
    "discofox": (1970, 2020), "ndw": (1980, 1980), "edm": (2000, 2020), "dnb": (1990, 2020), "eurodance": (1990, 2000), "techno": (1990, 2020), "house": (1990, 2020),
    "hiphop": (1990, 2020), "rnb": (1990, 2020), "metal": (1970, 2020), "punk": (1970, 2020), "indie": (1980, 2020),
}  # fmt: skip
REMAKES = {"house", "edm", "techno", "eurodance", "dnb"}  # where old hits come back as new dance tracks
SAD_PHASES = {"ceremony", "honour", "slow", "outro"}  # touching songs are welcome here
OCCASIONS = [
    "Hochzeit", "Polterabend", "Junggesellenabschied", "Verlobung", "Hochzeitstag", "Geburtstag", "Kindergeburtstag",
    "Silvesterparty", "Halloween", "Gartenparty",
    "Sommerfest", "Firmenfeier", "Weihnachtsfeier", "Karneval", "Abschlussfeier", "Einweihung",
    "Vereinsfest", "Einfach so",
]  # fmt: skip

GROUPS = {
    "limit": ("Grenzen", "Gelten immer. Die Reihenfolge spielt hier keine Rolle."),
    "genre": ("Welches Genre kommt als Nächstes?", "Die oberste Regel entscheidet. Nur bei Gleichstand zählt die nächste."),
    "song": ("Welche Songs kommen in den Block?", "Die oberste Regel entscheidet. Wünsche gehen immer vor Vorschlägen des Auto-DJ."),
    "order": ("In welcher Reihenfolge laufen sie im Block?", "Die oberste Regel entscheidet. Nur bei Gleichstand zählt die nächste."),
    "version": ("Welche Version eines Songs?", "Gelten immer. Die Reihenfolge spielt hier keine Rolle."),
    "text": ("Eigene Regeln", "In deinen Worten. Das Sprachmodell beachtet sie bei Vorschlägen, und bei der Genrewahl des Auto-DJ, auf Wunsch auch bei der Prüfung von Wünschen. Weiter oben ist wichtiger."),
}  # fmt: skip


def number(label: str, default: int, low: int, high: int) -> dict:
    return {"type": "number", "label": label, "default": default, "min": low, "max": high}


# Named by Belltower.News (https://www.belltower.news/liste-rechtsextremer-bands-und-liedermacher-50842/) or German
# state authorities. The host can edit the list.
FAR_RIGHT = [
    "Landser", "Lunikoff", "Die Lunikoff Verschwörung", "Stahlgewitter", "Kategorie C",
    "Makss Damage", "Sleipnir", "Kraftschlag", "Endstufe", "Spreegeschwader", "Sturmwehr", "Weisse Wölfe", "Hauptkampflinie",
    "Frontalkraft", "Hassgesang", "Oidoxie",
]  # fmt: skip

# kind: group, title, explanation, parameters, whether it may appear more than once
KINDS = {
    "block_max": ("limit", "Höchstens so viele Songs pro Genre", "Danach wechselt das Genre automatisch.", {"n": number("Songs", 4, 1, 20)}, False),
    "block_min": ("limit", "Mindestens so viele Songs pro Genre", "Fehlen Wünsche, füllt der Auto-DJ den Block bis zu dieser Zahl auf, auch wenn andere Genres warten.", {"n": number("Songs", 4, 1, 20)}, False),
    "no_same_genre": ("limit", "Nie zwei Blöcke desselben Genres hintereinander", "Nach einem Block kommt immer ein anderes Genre. Ausnahme: Es ist kein einziges anderes Lied verfügbar, dann läuft lieber Musik als Stille.", {}, False),
    "one_artist": ("limit", "Kein Interpret zweimal im selben Block", "Auch als Gast in einem anderen Song. Weitere Wünsche dieses Interpreten kommen im nächsten Block des Genres. Nur Songs, die du als DJ selbst einsortierst, sind ausgenommen.", {}, False),
    "no_repeat": ("limit", "Kein Titel zweimal", "Ein Wunsch wird abgelehnt, wenn der Titel in dieser Zeit schon lief, auch in anderer Version oder von anderen Interpreten. Der Auto-DJ wiederholt am selben Abend nie.", {"hours": number("Stunden", 12, 1, 12)}, False),
    "late": ("limit", "Später am Abend härter", "Diese Genres laufen nur in diesem Zeitfenster, Wünsche dafür warten bis dahin. Im Fenster streut der Auto-DJ ab und zu einen solchen Block ein, wechselt dabei zwischen den Genres ab und sucht dafür bewusst schrägere und härtere Songs aus.", {"from": {"type": "time", "label": "ab", "default": "00:00"}, "to": {"type": "time", "label": "bis", "default": "06:00"}, "genres": {"type": "genres", "label": "Genres", "default": ["techno", "metal", "ballermann"]}, "every": number("Jeder wievielte Block", 3, 1, 10)}, False),
    "same_crowd": ("limit", "Passt zu denen, die gerade tanzen", "Das nächste Genre muss dem Publikum gefallen, das gerade auf der Tanzfläche ist: Schlager folgt auf deutschen Pop, Disco oder Swing, aber nie auf Rock oder Metal. Passt ein Wunsch nicht, spielt der Auto-DJ zuerst ein Genre als Überleitung. Ruhige Genres wie Balladen sind ausgenommen, ebenso Genres, die du als DJ selbst wählst.", {}, False),
    "phase_waits": ("limit", "Wünsche warten auf die passende Phase", "Beim Essen läuft kein Techno: Passt das Genre eines Wunsches nicht zur Phase, die du im DJ-Pult eingestellt hast, wartet er. Bei „Automatisch“ wartet nichts.", {}, False),
    "guest_max": ("limit", "Offene Wünsche pro Gast", "Mehr Wünsche gehen erst, wenn einer gespielt wurde.", {"n": number("Wünsche", 3, 1, 50)}, False),
    "guest_wait": ("limit", "Wartezeit zwischen zwei Wünschen", "Gilt für jeden Gast einzeln. Abstimmen geht immer.", {"minutes": number("Minuten", 5, 1, 120)}, False),
    "vote_out": ("limit", "Abgewählte Songs fliegen raus", "Hat ein Vorschlag des Auto-DJ so viele Stimmen mehr gegen sich als für sich, wird er ersetzt und kommt heute nicht wieder als Vorschlag. Wünsche von Gästen rutschen durch Gegenstimmen nur nach hinten. Songs, die du als DJ selbst einsortiert hast, bleiben.", {"n": number("Gegenstimmen", 2, 1, 50)}, False),
    "era_mix": ("limit", "Musik aus allen Zeiten mischen", "Auch wer in den 80ern geboren ist, will nicht nur Musik aus der eigenen Jugend. Der Auto-DJ zählt mit, aus welchen Jahrzehnten zuletzt Songs liefen, und sucht dann gezielt in denen, die zu kurz kamen. Der Rest neben der eigenen Zeit der Gäste verteilt sich auf neuere und ältere Hits. Beim Ankommen und Aufwärmen gibt es mehr Neues. Stellst du ein Jahrzehnt ein, gilt das.", {"own": number("Prozent aus der Jugend der Gäste", 40, 0, 100)}, False),
    "guest_taste": ("limit", "Passt zu den Jahrgängen der Gäste", "Der Auto-DJ spielt Songs, die mindestens ein Drittel der Gäste aus Kindheit, Jugend oder später kennt, dazu zeitlose Hits, die heute noch viel gehört werden. Songs aus der Jugend der Gäste haben Vorrang, außer „Musik aus allen Zeiten mischen“ ist an. Kommen neue Gäste dazu, passt sich das sofort an. Walzer, Swing und Volksmusik wählt er nur, wenn genug ältere Gäste da sind oder jemand das Genre mag. Das Sprachmodell prüft außerdem jeden Song: Passt er zu diesen Jahrgängen in der eingestellten Phase? Wünsche von Gästen sind immer erlaubt, ein im DJ-Pult gewähltes Jahrzehnt geht vor.", {}, False),
    "no_sad": ("limit", "Keine traurigen Songs", "Der Auto-DJ meidet traurige und melancholische Songs, auch wenn es große Hits sind. Ausgenommen sind Balladen-Blöcke und die Phasen Zeremonie, Ehrentanz, Engtanz und Ausklang. Die Stimmung schätzt das Sprachmodell anhand des Songtexts. Wünsche von Gästen sind immer erlaubt.", {}, False),
    "block_words": ("limit", "Gesperrte Interpreten und Wörter", "Songs mit diesen Interpreten oder Wörtern im Titel sind für Gäste und Auto-DJ gesperrt.", {"words": {"type": "words", "label": "Durch Komma getrennt", "default": []}}, True),
    "party_only": ("limit", "Zur Party nur echte Partysongs", "In den Partyphasen, auch bei „Automatisch“, schlägt der Auto-DJ nur Songs vor, die in öffentlichen Party-Playlists bei Deezer stehen. Für Ankunft, Essen, Ehrentanz und andere ruhige Phasen gilt das nicht, ebenso wenig für Kinderdisco, Wünsche der Gäste und besondere Genres wie Country oder Walzer, die in Party-Playlists kaum vorkommen.", {"n": number("Mindestens in so vielen Playlists", 1, 1, 50)}, False),
    "no_far_right": ("limit", "Keine rechten Interpreten", "Songs dieser Interpreten sind für Gäste und Auto-DJ gesperrt, auch als Gast in einem anderen Song. Die Liste kannst du ändern und ergänzen.", {"artists": {"type": "words", "label": "Durch Komma getrennt", "default": FAR_RIGHT}}, False),
    "block_genres": ("limit", "Gesperrte Genres", "Diese Genres laufen gar nicht.", {"genres": {"type": "genres", "label": "Genres", "default": []}}, True),
    "explicit": ("limit", "Explizite Titel sperren", "Ohne Uhrzeit den ganzen Abend, sonst nur bis zu dieser Uhrzeit. Ab 6 Uhr früh gilt die Sperre wieder.", {"from": {"type": "time?", "label": "erlaubt ab", "default": ""}}, False),
    "genre_related": ("genre", "Kein ähnliches Genre hintereinander", "Sonst bleibt zu lange dieselbe Gruppe auf der Tanzfläche. Nach Rock kommt also nie direkt Metal, Indie oder Punk, nach House kein Techno oder EDM, nach Disco kein Soul, nach Schlager kein Ballermann. Wünsche dafür warten, bis ein anderes Genre dazwischen lief. In ruhigen Phasen wie dem Essen wird nur nach Möglichkeit gewechselt. Ein Genre, das du als DJ selbst wählst, ist ausgenommen.", {}, False),
    "genre_smooth": ("genre", "Kein krasser Bruch", "Meidet Wechsel, die die Tanzfläche leeren, zum Beispiel von Schlager zu Hip-Hop, von R&B zu Techno oder von Dinner zu Ballermann.", {}, False),
    "genre_votes": ("genre", "Meiste Stimmen", "Zählt die Stimmen der Wünsche, die in den nächsten Block passen würden. So gewinnt kein Genre nur durch viele Einzelwünsche.", {}, False),
    "genre_dance": ("genre", "Dazu tanzen die meisten Gäste", "Zählt, wie viele Gäste das Genre bei der Anmeldung angekreuzt haben. Wählt der Auto-DJ ohne Wünsche, nimmt er nur Genres, zu denen jemand tanzt, und achtet unter ihnen auf Abwechslung. In ruhigen Phasen wie dem Essen zählt das nicht.", {}, False),
    "genre_oldest": ("genre", "Am längsten gewartet", "Das Genre mit dem ältesten offenen Wunsch.", {}, False),
    "genre_mood": ("genre", "Passt zu Anlass, Uhrzeit und Gästen", "Ohne passende Wünsche wählt der Auto-DJ live per Sprachmodell, ohne festen Zeitplan. Es kennt Anlass, Uhrzeit, die Jahrgänge der Gäste, die letzten Songs, die Stimmen des Abends und deine eigenen Regeln. Regeln darüber engen seine Auswahl ein.", {}, False),
    "genre_rest": ("genre", "Am längsten nicht gespielt", "Das Genre, dessen letzter Block am weitesten zurückliegt.", {}, False),
    "song_votes": ("song", "Meiste Stimmen", "Die Wünsche mit den meisten Stimmen kommen in den Block, der Rest wartet auf den nächsten Block dieses Genres.", {}, False),
    "song_fair": ("song", "Wer noch nicht dran war", "Wünsche von Gästen, von denen heute weniger Songs liefen.", {}, False),
    "song_known": ("song", "Party-Hits zuerst", "Der Auto-DJ nimmt lieber Songs, die auf Partys wirklich beliebt sind, als reine Radio-Hits. Maßstab ist, in wie vielen öffentlichen Party-Playlists bei Deezer ein Song vorkommt, dazu ein wenig die Beliebtheit bei Deezer insgesamt. Für Ehrentanz, ruhige Phasen und Kinderdisco zählen eigene Playlists. Bei Wünschen zählt die Regel nur, wenn mehr offen sind, als in den Block passen.", {}, False),
    "song_oldest": ("song", "Am längsten gewartet", "Der ältere Wunsch zuerst.", {}, False),
    "order_modern": ("order", "Von älter zu moderner", "Die Songs eines Blocks laufen nach Jahrzehnt: Nach einem neueren Song kommt kein älterer mehr. Ein älterer Wunsch wartet auf den nächsten Block des Genres. Steht die Regel ganz oben, steigt das Tempo nur noch innerhalb eines Jahrzehnts, sonst zählt sie nur bei Gleichstand.", {}, False),
    "order_tempo": ("order", "Tempo steigt", "Vom langsamsten zum schnellsten Song. Ein neuer Wunsch, der langsamer ist als der laufende Song, wartet auf den nächsten Block des Genres. Das Tempo stammt von Deezer, sonst misst es die App aus der Hörprobe.", {}, False),
    "order_votes": ("order", "Meiste Stimmen zuerst", "Der beliebteste Song läuft im Block zuerst.", {}, False),
    "order_oldest": ("order", "Zuerst gewünscht, zuerst gespielt", "Vorschläge des Auto-DJ kommen danach.", {}, False),
    "version_remake": ("version", "Alte Hits im neuen Dance-Gewand", "In Dance & House, EDM, Techno, Eurodance und Drum & Bass sucht der Auto-DJ für etwa die Hälfte der Songs flotte Neuauflagen von Hits, die die Gäste aus ihrer Jugend kennen, zum Beispiel „I’m Good (Blue)“ von David Guetta. Dafür gilt „Original statt Cover“ hier nicht. Mit den Jahrgängen der Gäste ändern sich auch die Vorlagen.", {}, False),
    "version_original": ("version", "Original statt Cover", "Der Auto-DJ spielt einen Titel immer vom Originalinterpreten, außer bei „Alte Hits im neuen Dance-Gewand“. Ob ein Song ein Cover ist, weiß das Sprachmodell. Gäste bekommen genau die Aufnahme, die sie sich wünschen.", {}, False),
    "version_studio": ("version", "Live-Versionen meiden", "Der Auto-DJ nimmt keine Live-, Akustik- oder Unplugged-Aufnahmen. In der Suche stehen sie ganz unten, Gäste können sie aber bewusst wünschen.", {}, False),
    "version_radio": ("version", "Radio Edit bevorzugen", "Gibt es einen Radio Edit oder eine Single-Version, läuft diese statt der Albumfassung, auch bei Wünschen. Radio-Mixe und Remixe von anderen zählen nicht als Radio Edit, der Auto-DJ meidet sie. Lange Fassungen und Extended Mixes stehen in der Suche unten.", {}, False),
    "text": ("text", "Eigene Regel", "", {"text": {"type": "text", "label": "Regel", "default": ""}, "wishes": {"type": "flag", "label": "Auch Wünsche danach prüfen und notfalls ablehnen", "default": True}}, True),
}  # fmt: skip


def minutes(clock: str) -> int:
    """Minutes since midnight. Raises ValueError for anything but a time of day."""
    hours, mins = (int(x) for x in clock.split(":"))
    if not (0 <= hours <= 24 and 0 <= mins < 60):
        raise ValueError(clock)
    return (hours * 60 + mins) % 1440


def clock_now() -> int:
    now = time.localtime()
    return now.tm_hour * 60 + now.tm_min


def _check_param(spec: dict, value):
    kind = spec["type"]
    if kind == "number":
        if type(value) is not int:
            raise UserError(f"„{spec['label']}“ braucht eine Zahl")
        return max(spec["min"], min(spec["max"], value))
    if kind in ("time", "time?"):
        if kind == "time?" and value in ("", None):
            return ""
        try:
            at = minutes(value)
        except (ValueError, AttributeError):
            raise UserError(f"„{spec['label']}“ braucht eine Uhrzeit wie 22:00") from None
        return f"{at // 60:02}:{at % 60:02}"
    if kind == "flag":
        return value is True
    if kind == "text":
        text = str(value or "").strip()[:500]
        if not text:
            raise UserError("Die eigene Regel ist leer")
        return text
    values = [str(v).strip()[:80] for v in value if str(v).strip()] if isinstance(value, list) else []
    if kind == "genres":
        values = [LEGACY.get(v, v) for v in values]
        values = [g for g in GENRE_NAMES if g in values]
    if not values:
        raise UserError(f"„{spec['label']}“ ist leer")
    return values[:200]


def check_rule(rule: dict) -> dict:
    """A clean copy of the rule. Raises UserError if it cannot work."""
    kind = rule.get("kind") if isinstance(rule, dict) else None
    if kind not in KINDS:
        raise UserError("Unbekannte Regel")
    _, title, _, specs, _ = KINDS[kind]
    given = rule.get("params") if isinstance(rule.get("params"), dict) else {}
    try:
        params = {k: _check_param(s, given.get(k, s["default"])) for k, s in specs.items()}
    except UserError as e:
        raise UserError(f"{title}: {e}") from None
    if kind == "late" and params["from"] == params["to"]:
        raise UserError(f"{title}: Anfang und Ende sind gleich")
    key = str(rule.get("id") or "")[:20] or secrets.token_hex(4)
    return {"id": key, "kind": kind, "on": rule.get("on") is not False, "params": params}


DEFAULT_FILE = ROOT / "rules.default.json"  # good practice for private parties in Germany
DEFAULT = json.loads(DEFAULT_FILE.read_text())


class Rules:
    def __init__(self, rules: list[dict] | None = None, file: Path | None = None):
        self.file = file
        self.phase = ""  # set by the host
        self.version = 1
        if rules is None and file:
            try:
                rules = json.loads(file.read_text())
            except FileNotFoundError:
                rules = None
            except (OSError, ValueError) as e:
                raise UserError(f"{file.name} ist nicht lesbar: {e}") from e
        self.items = self._check(DEFAULT if rules is None else rules)

    @staticmethod
    def _check(rules: list) -> list[dict]:
        if not isinstance(rules, list) or len(rules) > 200:
            raise UserError("Ungültige Regeln")
        out, ids = [], set()
        for rule in map(check_rule, rules):
            _, title, _, _, many = KINDS[rule["kind"]]
            if not many and any(r["kind"] == rule["kind"] for r in out):
                raise UserError(f"Die Regel „{title}“ gibt es schon")
            if rule["id"] in ids:
                rule["id"] = secrets.token_hex(4)
            ids.add(rule["id"])
            out.append(rule)
        groups = list(GROUPS)
        return sorted(out, key=lambda r: groups.index(KINDS[r["kind"]][0]))  # keeps the order inside

    def replace(self, rules: list, version: int):
        if version != self.version:
            raise UserError("Die Regeln wurden inzwischen woanders geändert, bitte neu laden")
        new = self._check(rules)
        if self.file:
            temp = self.file.with_suffix(".tmp")
            temp.write_text(json.dumps(new, ensure_ascii=False, indent=2) + "\n")
            temp.replace(self.file)
        self.items = new
        self.version += 1

    def describe(self) -> dict:
        return {
            "version": self.version,
            "items": self.items,
            "groups": [{"id": g, "title": t, "about": a, "ordered": g not in ("limit", "version")} for g, (t, a) in GROUPS.items()],
            "kinds": {
                k: {"group": g, "title": t, "about": a, "params": p, "many": m}
                for k, (g, t, a, p, m) in KINDS.items()
            },
        }

    # --- what the rules say

    def all(self, kind: str) -> list[dict]:
        return [r["params"] for r in self.items if r["kind"] == kind and r["on"]]

    def get(self, kind: str) -> dict | None:
        return next(iter(self.all(kind)), None)

    def order(self, group: str) -> list[str]:
        """Active kinds of a group, the most important first."""
        return [r["kind"] for r in self.items if r["on"] and KINDS[r["kind"]][0] == group]

    @property
    def most(self) -> int:
        return (self.get("block_max") or {"n": 1000})["n"]

    @property
    def least(self) -> int:
        return min((self.get("block_min") or {"n": 1})["n"], self.most)

    @property
    def rising(self) -> bool:
        """Whether the tempo rises, with order_modern above it only within a decade."""
        return self.order("order")[self.modern :][:1] == ["order_tempo"]

    @property
    def modern(self) -> bool:
        """Whether no song of a block may be from an earlier decade than the one before."""
        return self.order("order")[:1] == ["order_modern"]

    @property
    def texts(self) -> list[str]:
        return [r["text"] for r in self.all("text")]

    def blocked(self, genre: str) -> bool:
        return any(genre in r["genres"] for r in self.all("block_genres"))

    @staticmethod
    def _open(window: dict) -> bool:
        start, end = minutes(window["from"]), minutes(window["to"])
        return (clock_now() - start) % 1440 < (end - start) % 1440

    def late_genres(self) -> list[str]:
        """Genres that are kept for late at night, if it is late enough."""
        late = self.get("late")
        return late["genres"] if late and self._open(late) else []

    def _kept(self, genre: str) -> bool:
        """Whether the genre is only for late at night and it is too early."""
        late = self.get("late")
        return bool(late) and genre in late["genres"] and not self._open(late)

    def allowed(self, genre: str) -> bool:
        return not (self.blocked(genre) or self._kept(genre) or self.off_phase(genre))

    def suits_crowd(self, before: str | None, genre: str, native: bool = False) -> bool:
        """Whether those who dance to the genre before stay for this one.

        native: the last song was sung in the language of the country."""
        if self.get("genre_related") is not None and self.phase not in QUIET_PHASES | {"couples"} and related(before, genre):
            return False  # the same people would stay on the dance floor for too long
        if self.get("same_crowd") is None or before in (None, genre) or {before, genre} & CALM:
            return True
        if before == "pop" and genre in HOMELY:
            return native
        return before in HOMELY and genre == "pop" or any({before, genre} <= crowd for crowd in CROWDS)

    def suits_phase(self, genre: str) -> bool:
        """Whether the mood of the genre fits the phase the host set."""
        return genre in (PHASES[self.phase][2] or GENRE_NAMES)

    def suits_guests(self, genre: str, born: list[int], liked=()) -> bool:
        """Whether the genre suits the age of the guests, or at least somebody likes it."""
        if genre not in DATED or genre in liked or not born or self.get("guest_taste") is None:
            return True
        return sum(year <= DATED[genre] for year in born) * 3 >= len(born)

    def too_sad(self, mood: str, genre: str) -> bool:
        """Whether the Auto-DJ has to leave out a song of this mood."""
        return mood == "sad" and self.get("no_sad") is not None and genre not in ("ballad", "classic") and self.phase not in SAD_PHASES

    def off_phase(self, genre: str) -> bool:
        """Whether a wish of this genre has to wait for another phase of the party."""
        return not self.suits_phase(genre) and self.get("phase_waits") is not None

    def opens(self, genre: str) -> str | None:
        """When a genre that has to wait may play next."""
        return self.get("late")["from"] if self._kept(genre) else None

    def auto_genres(self, current: str | None, played: list[str] = (), liked=(), native: bool = False, born=()) -> tuple[list[str], bool]:
        """Genres the Auto-DJ may choose from, and whether it is time for a late night block.

        "liked" are genres that guests voted for or dance to."""
        free = [g for g in GENRE_NAMES if g != "other" and self.allowed(g)]
        free = [g for g in free if self.suits_phase(g)] or free
        if self.phase in ("", "party"):  # any other phase names its genres on purpose
            free = [g for g in free if g not in NICHE or g in liked and g not in CALM] or free
        free = [g for g in free if self.suits_guests(g, born, liked)] or free
        free = [g for g in free if g != current] or free
        free = [g for g in free if self.suits_crowd(current, g, native)] or free
        late = self.late_genres()
        if wild := [g for g in free if g in late]:
            blocks = [g for g, _ in groupby([*played, *([current] if current else [])])]
            since = next((i for i, g in enumerate(reversed(blocks)) if g in late), len(blocks))
            if since >= self.get("late")["every"] - 1:
                return wild, True
            free = [g for g in free if g not in late] or free
        return free, False


def related(a: str | None, b: str | None) -> bool:
    return {a, b} in RELATED


def close(a: str, b: str) -> bool:
    """Whether a song sorted as a may play in a block of b. Special genres are hard to tell apart."""
    return a == b or a in NEAR.get(b, ())


def harsh(a: str | None, b: str | None) -> bool:
    return {a, b} in HARSH


def choose(options: list, tests: list[tuple[str, Callable]]) -> tuple[list, str | None]:
    """Apply the rules in order, each keeps only the best of what the ones above left.

    Returns what is left and the last rule that made a difference."""
    decided = None
    for kind, key in tests:
        if len(options) < 2:
            break
        best = min(map(key, options))
        kept = [o for o in options if key(o) == best]
        if len(kept) < len(options):
            options, decided = kept, kind
    return options, decided


def title(kind: str) -> str:
    return KINDS[kind][1]
