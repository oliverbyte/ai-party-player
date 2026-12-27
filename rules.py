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

from lang import T, original, tell
from music import ROOT, UserError

RULES_FILE = ROOT / "rules.json"

GENRE_NAMES = {
    "pop": "Pop", "disco": "Disco", "soul": "Soul & Funk", "rnb": "R&B", "hiphop": "Hip-Hop",
    "house": "Dance & House", "eurodance": "Eurodance", "techno": "Techno", "trance": "Trance",
    "edm": "EDM", "dnb": "Drum & Bass",
    "latin": "Latin & Reggaeton", "reggae": "Reggae & Dancehall", "rock": "Rock",
    "indie": "Indie & Alternative", "punk": "Punk & Ska", "metal": "Metal",
    "ndw": "Neue Deutsche Welle", "schlager": "Schlager", "discofox": "Discofox", "ballermann": "Ballermann & Carnival", "folk": "Volksmusik & Oktoberfest",
    "country": "Country", "world": "Balkan & World", "swing": "Swing & Rock’n’Roll",
    "ballroom": "Waltz & Ballroom", "ballad": "Ballads & Soft Rock",
    "easy": "Easy Listening & Lounge", "dinner": "Jazz & Dinner", "classic": "Classical",
    "film": "Musicals & Film", "kids": "Kids’ Disco", "other": "Other",
}  # fmt: skip
GENRES = {
    "pop": "Pop of any decade and in any language: synth pop, Italo disco, Deutschpop, boy and girl groups, radio hits",
    "disco": "Disco of the seventies and today, including ABBA",
    "soul": "Soul, Funk, Motown",
    "rnb": "Contemporary R&B",
    "hiphop": "Hip-Hop, Rap",
    "house": "House, deep house, melodic house and other dance pop from the radio, for example Robin Schulz, Felix Jaehn or Stardust",
    "eurodance": "Eurodance and dance pop of the nineties, happy hardcore, for example Scooter or Snap!",
    "techno": "Techno and rave: the rave hits of the 90s and 2000s by for example Scooter, Marusha, Westbam, Da Hool, Zombie Nation, Brooklyn Bounce or Dune as well as modern hard techno and hardstyle. Driving and hard",
    "trance": "Trance, vocal trance, dream house: melodic and euphoric with long build-ups, for example by ATB, Paul van Dyk, Tiësto or Robert Miles",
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
    "techno": [
        "Zombie Nation Kernkraft 400", "Da Hool Meet Her at the Love Parade", "Scooter Hyper Hyper", "Marusha Somewhere Over the Rainbow",
        "Brooklyn Bounce Bass Beats & Melody", "Westbam Sonic Empire Members of Mayday", "Dune Hardcore Vibes", "Underworld Born Slippy", "Scooter Maria (I Like It Loud)",
        "U96 Das Boot", "Charly Lownoise & Mental Theo Wonderful Days", "Technohead I Wanna Be a Hippy", "Mark 'Oh Tears Don't Lie", "RMB Spring", "Headhunterz", "Techno Classics",
    ],
    "trance": [
        "ATB 9 PM (Till I Come)", "Robert Miles Children", "Paul van Dyk For an Angel", "Alice Deejay Better Off Alone", "Darude Sandstorm", "Energy 52 Café del Mar",
        "Faithless Insomnia", "Kai Tracid", "Tiësto Adagio for Strings", "Ian Van Dahl Castles in the Sky", "Chicane Saltwater", "Safri Duo Played-A-Live",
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
    "": "Automatic", "1950": "50s", "1960": "60s", "1970": "70s", "1980": "80s",
    "1990": "90s", "2000": "2000s", "2010": "2010s", "2020": "2020s",
}  # fmt: skip
# What the lyrics are sung in: name, and what it means for the model. "" = any
LANGUAGES = {
    "": ("Automatic", ""),
    "de": ("German", "in German"),
    "en": ("English", "in English"),
    "int": ("International", "neither in German nor in English, but for example in Spanish, Italian or French"),
}
LANGUAGE_NAMES = {
    "de": "German", "en": "English", "es": "Spanish", "fr": "French", "it": "Italian",
    "pt": "Portuguese", "nl": "Dutch", "tr": "Turkish", "pl": "Polish",
    "ru": "Russian", "sv": "Swedish", "da": "Danish", "el": "Greek", "ko": "Korean",
    "ja": "Japanese", "la": "Latin", "ar": "Arabic", "ro": "Romanian", "hr": "Croatian",
    "sr": "Serbian", "none": "Instrumental",
}  # fmt: skip
GERMAN_SPEAKING = {"DE", "AT", "CH"}
COUNTRIES = {
    "DE": ("Germany", "Germany"),
    "AT": ("Austria", "Austria"),
    "CH": ("Switzerland", "Switzerland"),
    "BE": ("Belgium", "Belgium"),
    "BR": ("Brazil", "Brazil"),
    "DK": ("Denmark", "Denmark"),
    "FI": ("Finland", "Finland"),
    "FR": ("France", "France"),
    "GR": ("Greece", "Greece"),
    "GB": ("United Kingdom", "the United Kingdom"),
    "IE": ("Ireland", "Ireland"),
    "IT": ("Italy", "Italy"),
    "HR": ("Croatia", "Croatia"),
    "LU": ("Luxembourg", "Luxembourg"),
    "NL": ("Netherlands", "the Netherlands"),
    "NO": ("Norway", "Norway"),
    "PL": ("Poland", "Poland"),
    "PT": ("Portugal", "Portugal"),
    "RO": ("Romania", "Romania"),
    "SE": ("Sweden", "Sweden"),
    "ES": ("Spain", "Spain"),
    "CZ": ("Czech Republic", "the Czech Republic"),
    "TR": ("Turkey", "Turkey"),
    "HU": ("Hungary", "Hungary"),
    "US": ("USA", "the United States"),
}
# Three genres mean something else in every country: name and description for the model.
LOCAL = {
    "DE": {
        "schlager": ("Schlager", "Classic and modern Schlager, Discofox, for example Helene Fischer or Roland Kaiser"),
        "ballermann": ("Ballermann & Carnival", "Ballermann, Malle hits, carnival and Kölsch hits, silly and quirky party Schlager"),
        "folk": ("Volksmusik & Oktoberfest", "Volksmusik, brass band and Oktoberfest songs"),
    },
    "AT": {
        "schlager": ("Schlager", "Schlager and Volks-Rock'n'Roll, for example Andreas Gabalier or Helene Fischer"),
        "folk": ("Austrian Volksmusik", "Traditional Austrian Volksmusik, brass band and Oktoberfest songs"),
        "ballermann": ("Après-Ski", "Après-ski and Ballermann hits, silly and quirky party Schlager"),
    },
    "CH": {
        "schlager": ("Schlager", "Schlager popular in Switzerland, for example Beatrice Egli or DJ Ötzi"),
        "folk": ("Swiss Volksmusik & Ländler", "Swiss Volksmusik, Ländler and yodelling"),
        "ballermann": ("Après-Ski", "Après-ski and Ballermann hits, silly and quirky party Schlager"),
    },
}  # fmt: skip


def set_country(code: str):
    """Give the genres the names and meanings they have in the country of the party."""
    name, english = COUNTRIES[code]
    local = LOCAL.get(code) or {
        "folk": ("Folk Music", f"Traditional folk music from {english}"),
        "schlager": ("Folk-Pop Dance Hits", f"Folk-pop songs people in {english} dance and sing to at family parties"),
        "ballermann": ("Quirky Party Hits", f"Silly, quirky novelty and party hits popular in {english}"),
    }  # fmt: skip
    for genre, (label, about) in local.items():
        GENRE_NAMES[genre], GENRES[genre] = label, about


set_country("DE")
RELATED = [
    {"rock", "metal"}, {"rock", "indie"}, {"rock", "punk"}, {"metal", "indie"}, {"punk", "metal"}, {"punk", "indie"},
    {"house", "techno"}, {"house", "eurodance"}, {"eurodance", "techno"},
    {"trance", "techno"}, {"trance", "house"}, {"trance", "eurodance"}, {"trance", "edm"}, {"trance", "dnb"},
    {"edm", "house"}, {"edm", "techno"}, {"edm", "eurodance"}, {"edm", "dnb"}, {"dnb", "techno"}, {"dnb", "house"}, {"dnb", "eurodance"},
    {"disco", "soul"}, {"soul", "rnb"}, {"disco", "rnb"}, {"rnb", "hiphop"}, {"latin", "reggae"},
    {"schlager", "ballermann"}, {"schlager", "folk"}, {"ballermann", "folk"},
    {"discofox", "schlager"}, {"discofox", "ballermann"}, {"discofox", "disco"},
    {"swing", "ballroom"}, {"dinner", "easy"}, {"dinner", "classic"}, {"easy", "ballad"}, {"swing", "easy"},
]  # fmt: skip
CALM = {"dinner", "easy", "classic", "ballad", "ballroom"}
HARSH = [
    {loud, g} for loud in ("metal", "techno", "trance", "punk", "hiphop", "ballermann", "eurodance", "edm", "dnb") for g in CALM
] + [
    {"metal", g} for g in ("schlager", "swing", "rnb", "soul", "latin", "reggae", "disco", "pop", "kids", "folk")
] + [
    {hard, g} for hard in ("techno", "trance", "dnb") for g in ("swing", "rnb", "soul", "schlager", "country", "kids", "folk")
] + [{"dinner", g} for g in ("schlager", "house", "rock")] + [
    {"classic", g} for g in ("schlager", "house", "rock", "disco", "latin")
] + [
    {"hiphop", g} for g in ("schlager", "folk", "ballermann", "kids")
] + [
    {"discofox", g} for g in ("metal", "techno", "trance", "dnb", "hiphop", "punk")
] + [{"ballermann", "rnb"}, {"ballermann", "soul"}, {"edm", "swing"}, {"edm", "folk"}, {"edm", "country"}]  # fmt: skip

# Genres in one group draw the same people to the dance floor.
CROWDS = [
    {"schlager", "ballermann", "folk"}, {"schlager", "disco", "swing"}, {"schlager", "ballermann", "disco"}, {"schlager", "ballermann", "eurodance"},
    {"pop", "disco", "soul", "rnb", "latin", "film"}, {"pop", "house", "eurodance", "latin", "disco"},
    {"pop", "hiphop", "rnb", "latin", "reggae", "house"}, {"house", "eurodance", "techno", "trance", "edm", "dnb"},
    {"rock", "indie", "punk", "metal"}, {"pop", "rock", "indie"}, {"rock", "country", "swing"},
    {"soul", "swing", "disco"}, {"world", "latin", "reggae"}, {"world", "pop"}, {"world", "folk"},
    # Similar genres do not follow each other, so pop has to lead to these and away from them.
    {"discofox", "pop", "latin"}, {"discofox", "schlager", "folk", "swing"}, {"discofox", "ndw", "eurodance"}, {"discofox", "rock"},
    {"ndw", "pop", "disco"}, {"ndw", "schlager", "ballermann"}, {"ndw", "rock"}, {"ndw", "eurodance"},
    {"pop", "metal"}, {"pop", "punk"}, {"pop", "techno"}, {"pop", "trance"}, {"pop", "edm", "hiphop", "latin"}, {"pop", "dnb", "hiphop"},
    {"country", "folk"}, {"country", "pop"}, {"kids", "film", "pop"}, {"kids", "disco"},
]  # fmt: skip
HOMELY = {"schlager", "ballermann", "folk"}  # follow pop only if it is sung in the local language

COUPLES = (
    "Couples dance the Discofox together. Danceable Schlager and Discofox songs with a steady beat that the guests know from their own time or that are hits today, no oldies, "
    "for example by Wolfgang Petry, Andrea Berg, Helene Fischer, Fantasy or Michael Wendler. Every such song is a couple dance and suits."
)
# Elsewhere couples dance to other music.
COUPLES_ABROAD = (
    "Time for dancing in couples. Only songs suited to swing, jive, rock'n'roll, cha-cha, rumba, waltz or the couple dances usual in the country.",
    ["swing", "ballroom", "latin", "disco", "pop", "schlager"],
)

# The host sets the phase live. key: name, what it means for the model, its genres (none = all)
PHASES = {
    "": ("Automatic", "", []),
    "arrival": ("Guests arriving", "Guests arrive and chat. Modern, relaxed feel-good songs in the background, no oldies and no disco.", ["easy", "pop", "soul", "rnb", "latin", "house", "indie"]),
    "dinner": ("Dinner", "Dinner. Restrained music that allows conversation, nobody dances.", ["dinner", "easy", "soul", "classic"]),
    "vibes": ("Good Vibes", "Shortly before the dancing starts. Cheerful, summery, light music, mostly pop but also relaxed reggae, Latin, house and soul, that puts everybody in a good mood and makes them look forward to dancing. Well-known feel-good songs, but neither the biggest party hits nor R&B, hip-hop and dancehall bangers, they are kept for the dance floor. No Schlager at all, nor German pop that sounds like it.", ["pop", "latin", "reggae", "house", "soul", "indie"]),
    "kids": ("Kids’ Disco", "The children dance. Well-known children's songs, songs with movements and clean, happy pop.", ["kids", "film", "pop", "disco"]),
    "honour": ("Dance of honour", "The dance of honour or first dance. Romantic, well-known songs for a slow dance or waltz.", ["ballad", "ballroom", "easy", "pop", "soul"]),
    "couples": ("Couples dancing", COUPLES, ["discofox", "schlager"]),
    "warmup": ("Warm-up", "The dance floor opens. Modern feel-good songs that everyone knows, moderate tempo. No oldies and no disco yet, they are kept for the peak of the party.", ["pop", "discofox", "soul", "latin", "house", "rnb", "reggae"]),
    "party": ("Party 100 %", "Peak time. Full energy, the biggest hits, everybody dances and sings along.", [g for g in GENRE_NAMES if g not in CALM | {"kids"}]),
    "singalong": ("Sing-along", "Everybody sings along. Only anthems whose refrain all guests know by heart.", ["pop", "ndw", "rock", "schlager", "ballermann", "disco", "folk", "film"]),
    "slow": ("Slow dancing", "Slow dancing. Romantic ballads everyone knows.", ["ballad", "soul", "rnb"]),
    "moment": ("Big moment", "A shared highlight such as midnight, the turn of the year or congratulations. Anthems to hug and sing along to that suit the occasion.", ["pop", "disco", "rock", "ballroom"]),
    "breather": ("Breather", "A short break for the dancers. Calmer, well-known songs with a good mood.", ["easy", "soul", "rnb", "pop", "reggae", "indie"]),
    "night": ("Late at night", "Late at night with those who are still up. Wild, quirky, loud, anything that makes them freak out.", ["ballermann", "techno", "trance", "edm", "dnb", "eurodance", "metal", "punk", "rock", "schlager", "ndw", "hiphop"]),
    "last": ("Last songs", "The last songs of the night. Emotional sing-along classics and well-known closing songs.", ["rock", "schlager", "pop", "disco", "ballad"]),
    "outro": ("Winding down", "The dancing is over, guests say goodbye and tidy up. Calm, warm, relaxed songs.", ["easy", "ballad", "soul", "indie", "dinner"]),
}  # fmt: skip
NOT_DANCED = {"dinner", "easy", "classic", "other"}  # not offered when guests say what they dance to
QUIET_PHASES = {
    "arrival", "dinner", "honour", "slow", "breather", "outro",
}  # fmt: skip
# Genres of an older generation, and up to which year of birth people usually ask for them.
DATED = {"ballroom": 1960, "swing": 1965, "folk": 1970}
# When well-known songs of a genre came out, if not in every decade: from and to.
GENRE_ERAS = {
    "disco": (1970, 1980), "discofox": (1970, 2020), "ndw": (1980, 1980), "edm": (2000, 2020), "dnb": (1990, 2020), "eurodance": (1990, 2000), "techno": (1990, 2020), "trance": (1990, 2020), "house": (1990, 2020),
    "hiphop": (1990, 2020), "rnb": (1990, 2020), "metal": (1970, 2020), "punk": (1970, 2020), "indie": (1980, 2020),
}  # fmt: skip
REMAKES = {"house", "edm", "techno", "trance", "eurodance", "dnb"}  # where old hits come back as new dance tracks
SOFT_PHASES = {"arrival", "dinner", "vibes"}  # nobody dances yet
EARLY_PHASES = {"arrival", "vibes", "warmup"}  # too early for old hits
SAD_PHASES = {"honour", "slow", "outro"}  # touching songs are welcome here
OCCASIONS = [
    "Wedding", "Wedding eve party", "Stag or hen party", "Engagement", "Wedding anniversary", "Birthday", "Children’s birthday",
    "New Year’s Eve party", "Halloween", "Garden party",
    "Summer party", "Company party", "Christmas party", "Carnival", "Graduation party", "Housewarming",
    "Club party", "Just because",
]  # fmt: skip

GROUPS = {
    "limit": ("Limits", "They always apply. The order does not matter here."),
    "genre": ("Which genre comes next?", "The topmost rule decides. The next one only counts in a tie."),
    "song": ("Which songs get into the block?", "The topmost rule decides. Wishes always go before suggestions of the Auto-DJ."),
    "order": ("In which order do they play in the block?", "The topmost rule decides. The next one only counts in a tie."),
    "version": ("Which version of a song?", "They always apply. The order does not matter here."),
    "text": ("Your own rules", "In your own words. The language model follows them for suggestions and when the Auto-DJ chooses a genre, and if you like also when it checks wishes. What is higher up matters more."),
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
    "block_max": ("limit", "At most this many songs per genre", "Then the genre changes automatically.", {"n": number("Songs", 4, 1, 20)}, False),
    "block_min": ("limit", "At least this many songs per genre", "If there are not enough wishes, the Auto-DJ fills up the block to this number, even if other genres are waiting.", {"n": number("Songs", 4, 1, 20)}, False),
    "no_same_genre": ("limit", "Break between blocks of the same genre", "Before a genre comes back, at least this many other genres play, even if the decade is another one. Wishes wait that long. Exceptions: genres you choose yourself as the DJ, the phase “Couples dancing”, which alternates on purpose, and if there is nothing else to play, because music is better than silence.", {"between": number("Other genres in between", 2, 1, 5)}, False),
    "no_same_decade": ("limit", "Never the same decade twice in a row", "Two blocks in a row come from different decades, even if their genres differ. If a genre only has songs of the decade that was just on, the Auto-DJ chooses another one. Exceptions: a decade you set at the DJ desk, songs you place yourself, and if there is nothing else to play.", {}, False),
    "one_artist": ("limit", "No artist twice in the same block", "Not even as a guest on another song. Further wishes for this artist come in the next block of the genre. Only songs you place yourself as the DJ are exempt.", {}, False),
    "one_decade": ("limit", "One decade per block", "All songs of a block come from the same decade: the one you set at the DJ desk, else that of the top wish or one the Auto-DJ chooses. A smaller part of them may be a few years older or newer. If there are too few such songs, the Auto-DJ also takes other decades instead of playing a short block. Only the last song may be from another decade, as a bridge to the next block. The Auto-DJ only takes the decade right before or after for that. Wishes from other decades play as this last song or wait for the next block of the genre. Songs you place yourself as the DJ are exempt.", {"years": number("Years a song may be older or newer", 5, 0, 10)}, False),
    "no_repeat": ("limit", "No title twice", "A wish is refused if the title has already played within this time, also in another version or by other artists. The Auto-DJ never repeats a title on the same evening.", {"hours": number("Hours", 12, 1, 12)}, False),
    "late": ("limit", "Harder later in the evening", "These genres only play in this time window, wishes for them wait until then. Within it the Auto-DJ mixes in such a block now and then, alternates between the genres and deliberately picks quirkier and harder songs.", {"from": {"type": "time", "label": "from", "default": "00:00"}, "to": {"type": "time", "label": "until", "default": "06:00"}, "genres": {"type": "genres", "label": "Genres", "default": ["techno", "metal", "ballermann"]}, "every": number("Every how many blocks", 3, 1, 10)}, False),
    "same_crowd": ("limit", "Suits those who are dancing now", "The next genre has to please the people on the dance floor: Schlager follows German pop, disco or swing, but never rock or metal. If a wish does not fit, the Auto-DJ first plays a genre that leads over to it. Calm genres such as ballads are exempt, and so are genres you choose yourself as the DJ.", {}, False),
    "phase_waits": ("limit", "Wishes wait for a suitable phase", "No techno during dinner: if the genre of a wish does not suit the phase set at the DJ desk, it waits. With “Automatic” nothing waits.", {}, False),
    "guest_max": ("limit", "Open wishes per guest", "More wishes are only possible once one has been played.", {"n": number("Wishes", 3, 1, 50)}, False),
    "guest_wait": ("limit", "Waiting time between two wishes", "Applies to each guest separately. Voting is always possible.", {"minutes": number("Minutes", 5, 1, 120)}, False),
    "vote_out": ("limit", "Songs voted down are dropped", "If a suggestion of the Auto-DJ has this many more votes against it than for it, it is replaced and not suggested again today. Votes against wishes of guests only move them back. Songs you place yourself as the DJ stay.", {"n": number("Votes against", 2, 1, 50)}, False),
    "era_mix": ("limit", "Mix music from all times", "Even those born in the 80s do not only want music from their own youth. The Auto-DJ keeps count of the decades the last songs came from and then looks for those that came too short. Apart from the guests’ own time, the rest is spread over newer and older hits. Well-known songs of today keep a party interesting for every age, so they always get their share, even if no guest is that young. While guests arrive and warm up there is more new music. If you set a decade, that counts.", {"own": number("Percent from the youth of the guests", 40, 0, 100), "modern": number("At least so many percent since 2010", 40, 0, 100)}, False),
    "guest_taste": ("limit", "Suits the age of the guests", "The Auto-DJ plays songs that at least a third of the guests know from childhood, youth or later, and timeless hits that are still heard a lot today. Songs from the youth of the guests come first, unless “Mix music from all times” is on. When new guests join, this adapts at once. It only chooses waltz, swing and folk music if there are enough older guests or if somebody likes the genre. The language model also checks every song: does it suit these ages in the phase you set? Wishes of guests are always allowed, and a decade chosen at the DJ desk comes first.", {}, False),
    "warmup_modern": ("limit", "Newer songs at the beginning", "In the phases “Guests arriving”, “Good Vibes” and “Warm-up” the Auto-DJ only plays songs from this year on. Disco and hits from the 70s and 80s come later, when everybody is dancing. Wishes of guests are always allowed, and a decade or a genre from another phase chosen at the DJ desk comes first.", {"since": number("Songs from this year on", 1990, 1950, 2020)}, False),
    "genre_since": ("limit", "Genres only from a certain year on", "Of these genres the Auto-DJ plays no older songs, in every phase. For different years add the rule several times. Wishes of guests are always allowed, and a decade chosen at the DJ desk comes first.", {"since": number("Songs from this year on", 2000, 1950, 2020), "genres": {"type": "genres", "label": "Genres", "default": ["schlager"]}}, True),
    "soft_start": ("limit", "No hard music before the dancing starts", "In the phases “Guests arriving”, “Dinner” and “Good Vibes” these genres do not play, nor does the Auto-DJ choose songs Apple Music lists as rock, metal or punk, in “Good Vibes” no Schlager either. Wishes for these genres wait for a later phase. Only a genre you choose yourself as the DJ is exempt.", {"genres": {"type": "genres", "label": "Genres", "default": ["rock", "metal", "punk", "indie", "hiphop", "techno", "trance", "edm", "dnb", "eurodance", "ballermann"]}}, False),
    "couples_own": ("limit", "No oldies for couples", "In the phase “Couples dancing” the Auto-DJ only plays songs from a time when at least half of the guests had already reached this age. It adapts when new guests join. As long as no year of birth is known, songs from 1990 on count. Wishes of guests are always allowed, and a decade or a genre from another phase chosen at the DJ desk comes first.", {"age": number("Age of the guests when the song came out", 10, 0, 40)}, False),
    "save_hits": ("limit", "Save the biggest hits for the dance floor", "In the phase “Good Vibes” the Auto-DJ leaves out the songs found in most public party playlists, so that they are still fresh when everybody is dancing. It also leaves out songs that are more at home in party playlists than in summer playlists, such as R&B and dancehall for peak time. Wishes of guests are always allowed.", {"n": number("About this many of the biggest party hits", 150, 1, 1000)}, False),
    "no_sad": ("limit", "No sad songs", "The Auto-DJ avoids sad and melancholic songs, even if they are big hits. Blocks of ballads and the phases dance of honour, slow dancing and winding down are exempt. The language model judges the mood by the lyrics. Wishes of guests are always allowed.", {}, False),
    "block_words": ("limit", "Blocked artists and words", "Songs by these artists or with these words in the title are blocked for guests and Auto-DJ.", {"words": {"type": "words", "label": "Separated by commas", "default": []}}, True),
    "party_only": ("limit", "Only real party songs at the party", "In the party phases, also with “Automatic”, the Auto-DJ only suggests songs that are in public party playlists at Deezer. This does not apply to arrival, dinner, dance of honour and other calm phases, nor to the kids’ disco, wishes of guests and special genres such as country or waltz, which hardly appear in party playlists. In the phase “Good Vibes” playlists with summer and feel-good music count instead.", {"n": number("In at least this many playlists", 1, 1, 50)}, False),
    "no_far_right": ("limit", "No far-right artists", "Songs by these artists are blocked for guests and Auto-DJ, also as a guest on another song. You can change and extend the list.", {"artists": {"type": "words", "label": "Separated by commas", "default": FAR_RIGHT}}, False),
    "block_genres": ("limit", "Blocked genres", "These genres do not play at all.", {"genres": {"type": "genres", "label": "Genres", "default": []}}, True),
    "explicit": ("limit", "Block explicit titles", "Without a time for the whole evening, otherwise only until that time. From 6 in the morning the block applies again.", {"from": {"type": "time?", "label": "allowed from", "default": ""}}, False),
    "genre_related": ("genre", "No similar genres in a row", "Otherwise the same group stays on the dance floor for too long. So rock is never followed directly by metal, indie or punk, house not by techno or EDM, disco not by soul, Schlager not by Ballermann. Wishes for them wait until another genre has played in between. In calm phases such as dinner the genre only changes where possible. A genre you choose yourself as the DJ is exempt.", {}, False),
    "genre_smooth": ("genre", "No harsh break", "Avoids changes that empty the dance floor, for example from Schlager to hip-hop, from R&B to techno or from dinner music to Ballermann.", {}, False),
    "genre_newer": ("genre", "More modern from block to block", "Each block comes from a later decade than the one before where possible, for example first the 80s, then the 90s or the 2000s. After the latest decade it starts over with older hits. Genres that have no songs of a later decade wait if there are others. A decade you set at the DJ desk comes first.", {}, False),
    "genre_votes": ("genre", "Most votes", "Counts the votes of the wishes that would fit into the next block. So no genre wins just because of many single wishes.", {}, False),
    "genre_dance": ("genre", "Most guests dance to it", "Counts how many guests ticked the genre when they signed up. When the Auto-DJ chooses without wishes, it only takes genres somebody dances to and varies among them. In calm phases such as dinner this does not count.", {}, False),
    "genre_oldest": ("genre", "Waiting the longest", "The genre with the oldest open wish.", {}, False),
    "genre_mood": ("genre", "Suits occasion, time and guests", "Without suitable wishes the Auto-DJ chooses live with the language model, without a fixed schedule. It knows the occasion, the time, the age of the guests, the last songs, the votes of the evening and your own rules. Rules above this one narrow down its choice.", {}, False),
    "genre_rest": ("genre", "Not played for the longest time", "The genre whose last block was the longest ago.", {}, False),
    "song_votes": ("song", "Most votes", "The wishes with the most votes get into the block, the rest waits for the next block of this genre.", {}, False),
    "song_fair": ("song", "Those whose turn has not come yet", "Wishes of guests who had fewer songs played today.", {}, False),
    "song_known": ("song", "Party hits first", "The Auto-DJ prefers songs that are really popular at parties to mere radio hits. What counts is how many public party playlists at Deezer contain a song, and to a small extent its popularity at Deezer overall. The dance of honour, calm phases, Good Vibes and the kids’ disco have playlists of their own. For wishes the rule only counts if there are more than fit into the block.", {}, False),
    "song_oldest": ("song", "Waiting the longest", "The older wish first.", {}, False),
    "order_modern": ("order", "From older to more modern", "The songs of a block play by decade: after a newer song no older one follows. An older wish waits for the next block of the genre. If the rule is at the top and “Tempo rises” comes right after it, both apply: no song is older or slower than the one before. Further down it only counts in a tie.", {}, False),
    "order_tempo": ("order", "Tempo rises", "From the slowest to the fastest song. A new wish that is slower than the running song waits for the next block of the genre. The tempo comes from Deezer, otherwise the app measures it from the preview.", {}, False),
    "order_banger": ("order", "Biggest hit last", "The more popular a song is, the later it plays in its block, so that the biggest hit comes last. What counts are public party playlists, charts and the votes of the guests. The Auto-DJ picks its songs so that this goes together with “Tempo rises” where possible. Without that rule above it, popularity alone decides.", {}, False),
    "order_votes": ("order", "Most votes first", "The most popular song plays first in the block.", {}, False),
    "order_oldest": ("order", "First wished, first played", "Suggestions of the Auto-DJ come after that.", {}, False),
    "version_remake": ("version", "Old hits in a new dance version", "In Dance & House, EDM, techno, trance, Eurodance and Drum & Bass the Auto-DJ looks for lively remakes of hits the guests know from their youth for about half of the songs, for example “I’m Good (Blue)” by David Guetta. “Original instead of cover” does not apply to them. As the ages of the guests change, so do the hits it starts from.", {}, False),
    "version_original": ("version", "Original instead of cover", "The Auto-DJ always plays a title by the original artist, except with “Old hits in a new dance version”. The language model knows whether a song is a cover. Guests get exactly the recording they wish for.", {}, False),
    "version_studio": ("version", "Avoid live versions", "The Auto-DJ takes no live, acoustic or unplugged recordings. In the search they are at the very bottom, but guests can choose them on purpose.", {}, False),
    "version_mixed": ("version", "Avoid excerpts from DJ mixes", "The Auto-DJ takes no recordings marked “Mixed”, for example “Get Lucky [Mixed]”. They are cut out of a DJ mix and begin or end in the middle of a transition. If a guest wishes for one, the normal version plays instead if there is one. In the search they are at the very bottom. Titles such as “Mixed Emotions” are not affected.", {}, False),
    "version_radio": ("version", "Prefer the radio edit", "If there is a radio edit or a single version, it plays instead of the album version, also for wishes. Radio mixes and remixes by others do not count as a radio edit, and the Auto-DJ avoids them. Long versions and extended mixes are at the bottom of the search.", {}, False),
    "text": ("text", "Your own rule", "", {"text": {"type": "text", "label": "Rule", "default": ""}, "wishes": {"type": "flag", "label": "Also check wishes against it and refuse them if need be", "default": True}}, True),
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
            raise UserError("“{field}” needs a number", field=T(spec["label"]))
        return max(spec["min"], min(spec["max"], value))
    if kind in ("time", "time?"):
        if kind == "time?" and value in ("", None):
            return ""
        try:
            at = minutes(value)
        except (ValueError, AttributeError):
            raise UserError("“{field}” needs a time such as 22:00", field=T(spec["label"])) from None
        return f"{at // 60:02}:{at % 60:02}"
    if kind == "flag":
        return value is True
    if kind == "text":
        text = original(str(value or "").strip()[:500])
        if not text:
            raise UserError("Your own rule is empty")
        return text
    values = [str(v).strip()[:80] for v in value if str(v).strip()] if isinstance(value, list) else []
    if kind == "genres":
        values = [LEGACY.get(v, v) for v in values]
        values = [g for g in GENRE_NAMES if g in values]
    if not values:
        raise UserError("“{field}” is empty", field=T(spec["label"]))
    return values[:200]


def check_rule(rule: dict) -> dict:
    """A clean copy of the rule. Raises UserError if it cannot work."""
    kind = rule.get("kind") if isinstance(rule, dict) else None
    if kind not in KINDS:
        raise UserError("Unknown rule")
    _, title, _, specs, _ = KINDS[kind]
    given = rule.get("params") if isinstance(rule.get("params"), dict) else {}
    try:
        params = {k: _check_param(s, given.get(k, s["default"])) for k, s in specs.items()}
    except UserError as e:
        raise UserError("{rule}: {error}", rule=T(title), error=e.text) from None
    if kind == "late" and params["from"] == params["to"]:
        raise UserError("{rule}: start and end are the same", rule=T(title))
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
                raise UserError("{file} cannot be read: {error}", file=file.name, error=str(e)) from e
        self.items = self._check(DEFAULT if rules is None else rules)

    @staticmethod
    def _check(rules: list) -> list[dict]:
        if not isinstance(rules, list) or len(rules) > 200:
            raise UserError("Invalid rules")
        out, ids = [], set()
        for rule in map(check_rule, rules):
            _, title, _, _, many = KINDS[rule["kind"]]
            if not many and any(r["kind"] == rule["kind"] for r in out):
                raise UserError("The rule “{rule}” exists already", rule=T(title))
            if rule["id"] in ids:
                rule["id"] = secrets.token_hex(4)
            ids.add(rule["id"])
            out.append(rule)
        groups = list(GROUPS)
        return sorted(out, key=lambda r: groups.index(KINDS[r["kind"]][0]))  # keeps the order inside

    def replace(self, rules: list, version: int):
        if version != self.version:
            raise UserError("The rules have been changed elsewhere in the meantime, please reload")
        new = self._check(rules)
        if self.file:
            temp = self.file.with_suffix(".tmp")
            temp.write_text(json.dumps(new, ensure_ascii=False, indent=2) + "\n")
            temp.replace(self.file)
        self.items = new
        self.version += 1

    def describe(self) -> dict:
        def shown(rule: dict) -> dict:
            return rule | {"params": rule["params"] | {"text": T(rule["params"]["text"])}} if rule["kind"] == "text" else rule

        return tell({
            "version": self.version,
            "items": [shown(r) for r in self.items],
            "groups": [{"id": g, "title": T(t), "about": T(a), "ordered": g not in ("limit", "version")} for g, (t, a) in GROUPS.items()],
            "kinds": {
                k: {"group": g, "title": T(t), "about": T(a), "params": {n: s | {"label": T(s["label"])} for n, s in p.items()}, "many": m}
                for k, (g, t, a, p, m) in KINDS.items()
            },
        })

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
        """Whether the tempo rises, also together with order_modern above it."""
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
        return genre in (PHASES[self.phase][2] or GENRE_NAMES) and not self.too_hard(genre)

    def too_hard(self, genre: str) -> bool:
        """Whether the genre is too hard as long as the guests arrive, eat or get in the mood."""
        rule = self.get("soft_start")
        return bool(rule) and self.phase in SOFT_PHASES and genre in rule["genres"]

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
        return self.too_hard(genre) or not self.suits_phase(genre) and self.get("phase_waits") is not None

    def opens(self, genre: str) -> str | None:
        """When a genre that has to wait may play next."""
        return self.get("late")["from"] if self._kept(genre) else None

    def gap(self) -> int:
        """How many other genres have to play before one comes back."""
        rule = self.get("no_same_genre")
        return 0 if rule is None else 1 if self.phase == "couples" else rule["between"]

    def recent(self, played: list[str], n: int | None = None) -> set[str]:
        """Genres of the last blocks, which should not come back yet."""
        n = self.gap() if n is None else n
        return set([g for g, _ in groupby(played)][-n:]) if n else set()

    def auto_genres(self, current: str | None, played: list[str] = (), liked=(), native: bool = False, born=()) -> tuple[list[str], bool]:
        """Genres the Auto-DJ may choose from, and whether it is time for a late night block.

        "liked" are genres that guests voted for or dance to."""
        free = [g for g in GENRE_NAMES if g != "other" and self.allowed(g)]
        free = [g for g in free if self.suits_phase(g)] or free
        if self.phase in ("", "party"):  # any other phase names its genres on purpose
            free = [g for g in free if g not in NICHE or g in liked and g not in CALM] or free
        free = [g for g in free if self.suits_guests(g, born, liked)] or free
        for n in range(self.gap(), 0, -1):  # with very few genres a shorter break has to do
            if some := [g for g in free if g not in self.recent([*played, *([current] if current else [])], n)]:
                free = some
                break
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


def title(kind: str) -> dict:
    return T(KINDS[kind][1])
