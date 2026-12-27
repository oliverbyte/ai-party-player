# AI Party Player

A party jukebox for Apple Music. Guests scan a QR code, wish for songs and vote. An Auto-DJ
arranges the songs in genre blocks, fills the gaps and explains every decision on the host page.

**Website:** <https://oliverbyte.github.io/ai-party-player/>

![The big screen shows the genre, the decade, the running song and what comes next](site/img/screen.png)

The pages are in English or German, whichever the browser of each guest prefers. The default rules are made for private parties in Germany, Austria and
Switzerland, but the country can be changed.

| File | Purpose |
|---|---|
| `app.py` | Web server and API |
| `party.py` | Wishes, votes, guests, Auto-DJ, playback state |
| `plan.py` | Calculates the order of songs and the reasons for it |
| `rules.py` | Kinds of rules, phases, occasions, genres, decades and countries |
| `genres.py` | Genres the host adds or changes |
| `genres.json` | Your own genres, edited on the host page (created when you first change them) |
| `rules.json` | Your rules, edited on the host page (created when you first change them) |
| `rules.default.json` | Default rules for "Restore the default rules" |
| `brain.py` | Language model: genres, suggestions, custom rules |
| `hits.py` | Popularity of songs at parties, from public playlists |
| `lang.py` | Picks the language of a page and translates texts |
| `locales/` | One file per language, English is written in the code |
| `tunnel.py` | Optional public address through Cloudflare |
| `tempo.py` | Measures the tempo of songs Deezer does not know |
| `music.py` | Apple Music search, charts and token |
| `journal.py` | Diary of the parties in `logs/` |
| `push.py` | Notifications on the phones of the guests |
| `web/` | Guest page, host page, big screen and player |
| `site/` | The website, built and published on every push |

## Setup (once)

You need [uv](https://docs.astral.sh/uv/), a current browser, an Apple Music subscription and a
paid membership in the [Apple Developer Program](https://developer.apple.com/programs/). The
subscription alone is not enough: Apple only lets apps play full songs with a developer key.
Without a key everything works, but only 30 second previews play.

1. In [Certificates, Identifiers & Profiles](https://developer.apple.com/account/resources/)
   create a *Media ID* with MusicKit enabled.
2. Under *Keys* create a key with *Media Services* for this Media ID. Download the `.p8` file
   (possible only once) and put it into this folder.
3. Copy the values from `.env.example` to `.env`: `APPLE_TEAM_ID`, `APPLE_KEY_ID` and
   `APPLE_KEY_FILE`.
4. Set `LLM_*` to an OpenAI-compatible model. Without a model the Auto-DJ falls back on songs it
   knows and on the charts, and custom rules have no effect.

## Start

```sh
uv run app.py
```

- **Big screen:** the address printed at the start, or the link on the host page, on the computer connected to the speakers. Press
  "Play music here" and sign in to Apple Music once. This tab plays the music, keep it open.
  The button at the top right, the key F or a double click switches to full screen.
- **Host page:** <http://127.0.0.1:8420/admin> on this computer, or on your phone in the same Wi-Fi
  with the local QR code or link under Party. Do not share that link. To lock out all phones, delete
  `.admin-key` and restart.
- **Guests:** scan the QR code on the big screen, from anywhere with a tunnel (see below), else in the same Wi-Fi. They enter their name and year
  of birth and tick the genres they surely dance to. Both guide the Auto-DJ
  and can be changed later.

### A secret address for each party

Guests and the big screen are only served at an address with a random code, `/party/<code>` and `/party/<code>/screen`, even
on this computer. The big screen and the host page work only in the same network, never through the tunnel. The host
page `/admin` has no code, other devices need the link with the key. With a tunnel the QR code on the big screen always leads
to the public address. The host page offers
every link as text and QR code. Only this computer plays music, on other devices the big screen is silent.
"Start a new party" under Party deletes guests, wishes and history and makes a new code, the old one stops working.

### Reachable from the internet

With `TUNNEL=on` in `.env` a [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/)
makes the guest page reachable, and only that one, so guests need not be in the same Wi-Fi. Install `cloudflared` first
(`brew install cloudflared`), no account is needed. The app still runs on this computer only, and no keys or files are
uploaded. Cloudflare forwards the requests and could read them, including the names of guests.
The Apple token never leaves this computer, because only `127.0.0.1` gets it.

The address is random. It survives a restart of the app, but not one of the computer or if the app is off for more than
10 minutes. Then guests have to scan and sign up again. For an address that stays you need a domain in your Cloudflare
account:

```sh
cloudflared tunnel login                              # choose the domain in the browser
cloudflared tunnel create party
cloudflared tunnel route dns party party.example.com
```

Then set `TUNNEL_NAME=party` and `PUBLIC_URL=https://party.example.com` in `.env`. The keys of the tunnel stay in
`~/.cloudflared`, do not share them.

The host page has seven areas: **Live** (phase, genre, decade, language, volume and the plan), **Search** (find,
wish or play a song), **Party** (occasion, country, QR codes and links, playlist),
**Audience** (years of birth, genres and what each guest did, ✕ removes a guest), **Genres**, **Rules** and
**Diary** (everything that happened, by evening and kind).

### Diary

`logs/` holds one file per evening with one JSON object per line: every song with the reasons for it, how long it was heard, wishes,
votes, searches (also refused ones and why), everything the DJ did, changed rules, planned genres and the messages of the program. It is
meant for finding errors and for improving the Auto-DJ later, for example with a language model. The files stay on this computer
and are never deleted by the app. The host page shows them under **Diary**. Guests appear under a tag, their names and years of birth only where they sign up.

```sh
jq -c 'select(.event == "song") | [.at, .song.artists, .song.name, .why]' logs/2027-01-01.jsonl
```

## How songs are arranged

1. **Next genre:** the genre rules decide, by default the votes of the guests,
   then how many of them dance to a genre. Without wishes the
   Auto-DJ chooses by phase, occasion, country, time, age of the guests, votes of the evening and
   your custom rules.
   Similar genres such as rock, indie, punk and metal never follow each other, else the same people would stay on the
   dance floor for too long.
   The next genre has to suit those who dance now: Schlager follows German pop or disco, never rock or metal. If a
   wish does not fit, the Auto-DJ first plays a genre that leads over to it.
2. **Songs of the block:** wishes go first, those with the most votes before others. The Auto-DJ
   fills up the block, with well-known hits before unknown songs. What counts is how many public party
   playlists at Deezer contain a song, not its place in the radio charts. The first dance, quiet phases and children's
   parties have playlists of their own. They are counted once a month, in the background.
   During the party itself the Auto-DJ only suggests songs that are in at least one of the party playlists.
   Before that, in the phase "Good Vibes", it plays summery feel-good pop and saves the 150 biggest party hits for the dance floor,
   as well as songs more at home in party playlists than in summer playlists.
   While guests arrive, eat or get in the mood, nothing hard plays: no rock, metal, punk or techno, wishes for them wait.
   In the phase "Couples dancing" it plays no oldies, only songs from the youth of the guests or later.
3. **Order in the block:** no song is older or slower than the one before, and where possible the biggest hit comes last. A wish that does not fit in waits for the
   next block of its genre.
4. **After 4 songs** the genre changes. At least two other genres (adjustable) play before one comes back, unless
   nothing else is available. Then music is better than silence.
5. **The same title never plays twice**, not even as another version or by another artist.
6. **No artist twice in one block**, not even as a guest on another song. Further wishes wait for the next block.
7. **One decade per block**: the one set by the host, else that of the top wish or one the Auto-DJ chooses. One of
   three or four songs may be up to 5 years older or newer (adjustable). If there are too few, other decades fill the block rather than leaving it
   short. Only the last song may be from another decade, as a bridge to the next block, for the Auto-DJ only from the one right before or after. Wishes from other decades take
   that place or wait.

The host page lists the rest of the running block and all later blocks. Drag songs within their block to change
the order, which then outranks tempo and votes until that block is over.

On phones guests can allow notifications: then the phone tells them when their song is next and when it plays, also while the page is
closed. This needs the tunnel (browsers only allow it over https) and, on iPhones, the page on the home screen. The messages are encrypted
and go through the push service of the browser's maker. The key for it is made on this computer (`.push-key`).
The guest page has a small navigation for its sections: taste, wish and what comes next. The running song is on the big
screen. "Why?" unfolds in short why a song comes. Every planned block
says there why its genre was chosen, on the host page in more detail.
"+ 1 more song" makes the running block one song longer than the rules say, and the Auto-DJ picks a song that fits.
"Play now" next to a later genre goes straight to it. Suggestions and wishes before it are planned anew.
✕ leaves out the whole genre: it pauses for two blocks, and wishes for it wait. Songs do not overlap, since Apple's web player
plays one at a time, but the next one is loaded early, so one fades out and the other fades in without a gap.

Guests without a song in mind choose a genre, a decade or a language and get matching songs that are popular at parties. The one
they pick becomes a wish like any other.
After a wish or a vote for a song a card thanks the guest and says when the song is expected. Another one appears when it is next and when it plays.
Guests can vote for and against every planned song. A suggestion of the Auto-DJ that gets a vote becomes a
wish. With two more votes against than for it, it is replaced. Wishes of guests only move back.

The genre always has to suit the phase: no ballads at the peak of the party. The host can still choose any
genre, those that suit the phase are listed first. A chosen genre always gets a full block with the number of songs from the rules, even with the
Auto-DJ switched off.

The music only stops when the host pauses it. A stock of songs that follow the rules is always
ready for when suggestions are late, even with the Auto-DJ switched off. If a song fails or the
player hangs, the next one starts. If there is nothing new at all, an earlier song is repeated.

The plan is recalculated after every wish, vote and rule change. The host page shows the
expected time and every reason for each song: selection, phase, genre, decade, language, how well known it is,
original or cover, version and order. The big screen only shows the current genre, decade and song, who wished or voted for it and
after how many songs which genre comes next, and how many guests are active: those who had the guest page
open in the last 10 minutes. Every song has its own colours and either swinging
beams, placed and moving in one of eight ways, or a faint pattern, livelier the faster it is.

### Rules

All of this can be changed under "Rules" on the host page: edit, switch off, delete, add and
reorder. In the groups for genre, wishes and order, the topmost rule decides and the next one only breaks
ties. Each rule is explained there.

You can also describe a new rule in your own words. The model turns it into a matching kind of
rule where possible, otherwise it stays a custom rule. Check it, then save. Custom rules guide the
model but are not enforced as strictly as the built-in ones.

The songs have to suit the age of the guests. The Auto-DJ only takes songs that at least a third of them know from
childhood or later, or timeless hits. It plays waltz, swing and folk music only for older guests or if somebody likes
them. The model also checks each song against the phase and the years of birth. All of this follows the guests: as soon as
new ones change the mix of ages, songs and genres planned already are checked again. Wishes are always fine.

The Auto-DJ leaves out sad songs, except in blocks of ballads and in phases such as the first dance. Guests may
still wish for them.

"Mix music from all times" counts from which decades the last songs came and looks for those that came too short.
Well-known songs since 2010 always get at least 40 %, also if no guest is that young.
By default 40 % are from the youth of the guests, the rest are newer and older hits. In house, EDM, techno, trance, Eurodance and
Drum & Bass about half of the suggestions are modern remakes of hits the guests know from their youth.

"More modern from block to block" moves on in time where possible: after a block of the 80s comes one of the 90s or
2000s. After the latest decade it goes back to older hits and starts over. "Never the same decade twice in a row" makes sure that two
blocks in a row differ, even if a genre has no later songs.

While guests arrive and the dance floor warms up, the Auto-DJ plays no disco and only songs from 1990 on. Older hits are kept for the peak of the party.
Guests may still wish for them, wishes for genres such as disco then wait for that phase.

Schlager only plays from 2000 on, Discofox and Ballermann from 1990 on. The rule "Genres only from a certain year on" sets this for any genre.

The Auto-DJ prefers the original artist to covers and avoids live versions and excerpts from DJ mixes ("Mixed"), and radio edits replace longer versions where they exist, also for
wishes. All of these are rules as well. The language model tells what is a cover. Guests always get the
recording they chose.

"Harder later in the evening" keeps techno, Drum & Bass, metal and Ballermann for after midnight and then mixes in
such a block every now and then.

### Phase, genre, decade, language, occasion and country

Each of these can be set or left on "Automatic", then the Auto-DJ decides.

- **Phase:** guests arriving, dinner, good vibes, dance of honour, couples dancing, full party, last songs and
  more. It limits the genres. Wishes that do not fit wait for a suitable phase.
- **Phase and genre:** 15 phases from arrival to the last goodbye and 32 genres. The Auto-DJ plays special ones such as
  children's songs, waltz, country or classical music only if the phase asks for them or guests like them.
- **Own genres:** the area "Genres" adds, changes, switches off and deletes genres. The name is enough, the model
  fills in the description, the most similar built-in genre, the decades and example songs, all of which can be
  edited. An own genre takes over from the similar one which phases, guests and transitions suit it. Songs known
  already are sorted anew, and when it is deleted they go back to the similar genre. Built-in genres can be renamed,
  described differently and switched off, but not deleted.
- **Genre:** applies to the next block, then it goes back to "Automatic".
- **Decade:** when the songs were first released, independent of the genre. It applies until you
  change it and only guides the Auto-DJ, guests may wish for songs of any decade. On "Automatic" the Auto-DJ picks
  a focus for each of its blocks. The model names the year of the first release, because Apple often
  gives that of a compilation.
- **Language:** German, English or international, which means any other language. It only guides the
  Auto-DJ, too. On "Automatic" it picks a focus for its blocks, as for the decade.
- **Name of the party:** shown on the big screen and the guest page. The Auto-DJ takes it into account, for example "Anna turns 40".
- **Occasion:** wedding, birthday, New Year's Eve and so on. On "Automatic" the model infers it from the date.
- **Country:** decides which party classics and local hits are chosen. "Automatic" is the country
  of your Apple Music subscription, `MARKET` in `.env`.

### Languages

Each page is in the language the browser asks for: the big screen may be in German while a guest reads English. This also goes
for the reasons, the rules and what the language model writes for the guests. Rules in your own words stay as you wrote them.

English is written in the code and is used for every browser without a language of its own. To add one, copy `locales/de.json` to for
example `locales/fr.json`, translate the right-hand side, keep the names in `{…}` and set `@language` to the English name
of the language. The tests report texts that are missing.

### Where the default rules come from

They summarise advice from working DJs for private parties, not scientific findings:
[DJ Walli](https://www.djwalli.de/party-musik-fuer-die-hochzeit-50-songs-fuer-die-tanzflaeche/),
[Event DJ Stuttgart](https://eventdj-stuttgart.de/hochzeitsplaylist-fuer-alle-generationen/),
[Karl Kane](https://karlkane.de/geburtstags-dj/),
[DJ Playlisten Center](https://dj-playlisten-center.de/blog/silvester-lieder),
[Elation DJs](https://elationdj.com/blog/keep-dance-floor-packed/),
[KMBRK](https://www.kmbrk.com/wedding-reception-dj-mistakes-avoid/).

## Good to know

- The Auto-DJ only picks Christmas songs if the occasion is "Christmas party". Guests can always
  wish for them.
- The tempo comes from Deezer, if need be from another release of the same recording. If Deezer does not know it,
  the app measures it from Apple's 30 second preview, for which it needs `ffmpeg` or a Mac. Only if that fails too the
  model estimates it, shown as "approx.". Deezer
  often lists slow songs at double tempo, so the app halves 130 BPM and more for sad and calm songs, 165 and more for hip-hop, R&B and reggae and 185 and
  more for all others.
- The model judges the mood of a song by the first lines of its lyrics from [LRCLIB](https://lrclib.net). Artist
  and title are sent there. If there are no lyrics, it relies on what it knows about the song.
- Songs fade out and the next one starts. Apple does not allow real mixing of its songs.
- Without an Apple key, Apple allows only about 20 searches a minute.
- Guests are recognised by a cookie. Whoever signs up again with the same name and year of birth, maybe on another device, is the
  same guest, and the newest genres count. So two guests of the same name and age have to use different names.
- Wishes, votes and history survive a restart for 12 hours. For a new party earlier than that,
  press "Start a new party" under Party.
- With `HOST=127.0.0.1` in `.env` only this computer can open the pages.

Tests: `uv run python -m unittest`

## License

[AGPL-3.0](https://github.com/oliverbyte/ai-party-player/blob/main/LICENSE). You may use, change and share the app. If you offer a changed version to others, also over a network,
you have to publish its source code under the same license.
