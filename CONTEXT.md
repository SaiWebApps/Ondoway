# Ondoway

Ondoway builds GPS-triggered audio walking tours: a person asks for a day in a
city and hears stories told at the places where they stand. One context covers
the whole product — planner, authoring, playback, workbench.

## Language

**Lens**:
An area of interest a traveller picks to steer their day. The app, the code
and the corpus all use this one word. One concept with four roles: it
steers which places are picked, constrains which beats may speak at a stop,
colours the diction of the narration, and labels the served lens on screen.
A parent lens stands for all of its children. The vocabulary is fixed — a
closed set, not free text.
_Avoid_: subject, category, topic, genre, interest tag, filter (it also
orders and labels), register (one of its roles, not the concept)

**Beat**:
One unit of corpus story, tied to a place and tagged with exactly one leaf
lens. Beats are the only source of a stop's words.

**Stop**:
One place on a day's route where the walker stands and a piece of the story
plays.

**Leg**:
The walk between two consecutive stops. A leg's narration belongs to that
specific pair; when the pair changes, the old words no longer apply.

**Footprint**:
The area whose entry makes a stop's piece play. Large places have large
footprints; words that claim "right here" are true only near the thing
itself, never at the footprint's edge.

**Anchor**:
A reviewed spot inside a large place's footprint where one chapter of the
story plays — a grave, a wall, a doorway.

**Replan**:
A mid-walk re-cut of the day: the same places kept and re-ordered, no new
audio owed. Every kept line is re-checked where it now lands; a line that is
no longer true is dropped — silence over wrongness — its script rewritten at
once and its audio caught up in the background.

## Story quality

**Gravity**:
How strongly a place pulls visitors, from 1 (little known) to 5 (world famous).
It decides how many stories a place can carry and how short a story may be:
a single striking fact can stand alone at a low-gravity place, while at a
high-gravity place short pieces are joined into fewer, stronger stories.
_Avoid_: importance tier (the code's name for the same number)

**Publishable story**:
A story that is true after its facts are looked up, tells the listener where
to look, and is worth hearing — a person, an event, or something to see or
remember. A list of dates, hours or past shows is never publishable.

**Fact label**:
How sure a fact is, which decides how a story may say it. Exactly one of
five: fact (settled and sourced, told plainly), changed (true once, told
with its time), legend (a tale that may not have happened, told as a tale),
fiction (a film or book set at the place, told as fiction), disputed (real
sources disagree, told as a range or both views).
_Avoid_: confidence, verified, doubtful

**Look-up**:
What is known about a fact from outside its book: its fact label, the
sentence to tell, its sources and the day it was checked. A person or the
engine makes it; the freshest answer wins, and none is trusted after a year.
_Avoid_: verification, fact-check result

**Adding a book**:
Putting one more book's facts into a city whose stories earlier books wrote.
Only the places the new book touches are rebuilt; every other story stays as
it is. Books go in one at a time, the first one included.
_Avoid_: re-ingest, merge run

**Refresh**:
The yearly run that looks up again every fact whose look-up is over a year
old, and rewrites only the stories whose telling changed.

**Edited story**:
A story someone changed by hand after the engine wrote it. A run that would
rebuild its place stops and names it; facts are fixed through look-ups.

## Doors and hours

**Door**:
A place the walker must enter to get its value — a museum, a church, a
walled garden, a market hall. A place with a door has hours; a street, a
bridge or an open square has none.
_Avoid_: gated (code word for the same thing)

**Hours source**:
Where a place's hours came from. Exactly one of three: the map, a guess, or
unknown. The source decides how the hours are spoken; nothing else does.
_Avoid_: verified, official, confirmed, tier, corroborated

**Map hours**:
Hours copied as-is from OpenStreetMap, the top level of trust. Spoken
plainly, with no hedge.
_Avoid_: dubious, unverified, moderate confidence

**Guess**:
Hours a model produced without a map entry to copy. Spoken as a guess. A
guess may say a place is closed but may never remove it from a day.

**Unknown**:
A door whose hours nobody holds. Never a reason to drop the place; the walker
hears that we could not confirm its hours.

**Closed report**:
A walker's mid-walk tap saying a door is shut. It replans that day and marks
the place's guess as contradicted for the next walker. One report never
rewrites hours.

**Standby**:
A backup place chosen, and its audio made, when a day is composed — one per
guessed stop. Offered as a one-sentence question when a closed report lands.
A standby always has map hours saying it is open on arrival.
_Avoid_: refill (adding places for any other reason, which is later work)
