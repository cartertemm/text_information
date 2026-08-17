# providers.py
# Selectable dictionary definition sources for the text information add-on.
# Copyright (C) 2018 Carter Temm

"""Definition sources.

Every provider turns a word into a normalised entry, so the formatting and audio code
never has to care where the data came from:

	{
		"phonetic": str or None,
		"meanings": [
			{
				"partOfSpeech": str,
				"definitions": [
					{"definition": str, "example": str, "synonyms": [str], "antonyms": [str]}
				],
				"synonyms": [str],
				"antonyms": [str],
			}
		],
		"audio": [(label, url)],
	}

That is deliberately the shape dictionaryapi.dev already returns, so `format_word_meaning`
and `get_entry_audio` keep working unchanged.
"""

from urllib.request import Request
from urllib.parse import quote

from logHandler import log
import hashlib
import json
import html
import re
import sys
import os

import definitions

sys.path.append(os.path.abspath(os.path.dirname(__file__)))
from bs4 import BeautifulSoup

sys.path.remove(sys.path[-1])


class Provider(object):
	"""A dictionary definition source.

	`name` is the internal identifier stored in the configuration, `displayName` is the
	untranslated label for the settings panel. Display names are translated where they
	are shown rather than here, so importing this module never depends on gettext having
	been installed yet.
	"""

	name = None
	displayName = None
	# Whether entries from this source can carry pronunciation audio
	providesAudio = False

	def fetch(self, word, reportErrors=True):
		"""Returns a normalised entry for `word`, or None when there isn't one.

		With reportErrors False, failures are logged but never spoken, so a caller can
		try another source or another form of the word silently.
		"""
		raise NotImplementedError


class DictionaryApiProvider(Provider):
	"""The Free Dictionary API (https://dictionaryapi.dev/).

	Terse, well structured, and the only source we have that carries pronunciation audio.
	"""

	name = "dictionaryapi"
	displayName = "Free Dictionary API (dictionaryapi.dev)"
	providesAudio = True

	def fetch(self, word, reportErrors=True):
		entry = definitions.fetch_word_entry(word, reportErrors=reportErrors)
		if entry is None:
			return None
		return {
			"phonetic": definitions.get_entry_phonetic(entry),
			"meanings": entry.get("meanings", []),
			"audio": definitions.get_entry_audio(entry),
		}


# Wiktionary entries can run to dozens of senses, which is unusable when spoken aloud.
WIKTIONARY_MAX_DEFINITIONS = 10
# Tags carrying editorial annotations rather than the definition itself. Nested lists hold
# sub-senses, which the API also returns as definitions in their own right, so leaving them
# in would repeat every sub-sense inside its parent.
WIKTIONARY_NOISE_SELECTORS = ("style", "sup", "ol", "ul")
# Separating tags with a space keeps words apart, but leaves gaps before punctuation
SPACE_BEFORE_PUNCTUATION = re.compile(r"\s+([,.;:!?%\)\]\}»”’])")
SPACE_AFTER_OPENING = re.compile(r"([\(\[\{«“‘])\s+")


def strip_html(markup):
	"""Reduces a fragment of Wiktionary markup to plain readable text."""
	if not markup:
		return ""
	soup = BeautifulSoup(markup, "html.parser")
	for selector in WIKTIONARY_NOISE_SELECTORS:
		for tag in soup.find_all(selector):
			tag.decompose()
	text = html.unescape(soup.get_text(" "))
	# Collapse the whitespace left behind by removed markup, then tidy the gaps that
	# separating every tag with a space introduces around punctuation
	text = re.sub(r"\s+", " ", text)
	text = SPACE_BEFORE_PUNCTUATION.sub(r"\1", text)
	text = SPACE_AFTER_OPENING.sub(r"\1", text)
	return text.strip()


class WiktionaryProvider(Provider):
	"""English Wiktionary, via the Wikimedia REST API.

	Far more reliable and much broader than dictionaryapi.dev, but definitions arrive as
	HTML, are grouped by language, and carry no pronunciation audio.
	"""

	name = "wiktionary"
	displayName = "Wiktionary"
	providesAudio = False

	def fetch(self, word, reportErrors=True):
		try:
			req = Request(
				definitions.WIKTIONARY_DEFINITION_URL + quote(word),
				headers=definitions.wikimedia_headers(),
			)
			response = definitions.read_response(definitions.urlopen_with_retry(req, timeout=10))
		except definitions.HTTPError as h:
			if h.code == 404:
				log.debug(f"No Wiktionary page for word: {word}")
				# translators: The message spoken when a word was not found.
				definitions.report_failure(_("unable to find definition for word"), reportErrors)
			elif h.code in definitions.RETRYABLE_STATUS_CODES:
				log.error(f"Wiktionary unavailable for {word!r} after {definitions.RETRY_ATTEMPTS} attempts: {h}")
				# translators: message spoken when the dictionary service is temporarily unreachable
				definitions.report_failure(_("dictionary service unavailable, please try again"), reportErrors)
			else:
				log.error(f"HTTPError fetching Wiktionary definition for {word!r}: {h}")
				# translators: error
				definitions.report_failure(_("error") + ": " + str(h), reportErrors)
			return None
		except Exception as e:
			log.error(f"Error fetching Wiktionary definition for {word!r}: {e}", exc_info=True)
			# translators: error
			definitions.report_failure(_("error") + ": " + str(e), reportErrors)
			return None
		try:
			sections = json.loads(response).get("en", [])
		except (ValueError, TypeError) as e:
			log.error(f"Unexpected Wiktionary response for {word!r}: {e}")
			# translators: error
			definitions.report_failure(_("error") + ": " + str(e), reportErrors)
			return None
		# The English group can still contain Translingual entries (symbols, letters), which
		# are noise for a definition lookup. Keep them only when there is nothing else.
		english = [s for s in sections if s.get("language") == "English"]
		meanings = self.build_meanings(english or sections)
		if not meanings:
			log.debug(f"Wiktionary has a page for {word!r} but no usable English definitions")
			# translators: The message spoken when a word was not found.
			definitions.report_failure(_("unable to find definition for word"), reportErrors)
			return None
		return {"phonetic": None, "meanings": meanings, "audio": []}

	def build_meanings(self, sections):
		meanings = []
		remaining = WIKTIONARY_MAX_DEFINITIONS
		for section in sections:
			if remaining <= 0:
				break
			usable = []
			for sense in section.get("definitions", []):
				if len(usable) >= remaining:
					break
				text = strip_html(sense.get("definition"))
				# Some senses are only a grammatical label, and read as nothing once stripped
				if not text:
					continue
				usable.append((text, self.get_examples(sense)))
			senses = [
				{
					"definition": text,
					"example": example,
					"synonyms": [],
					"antonyms": [],
				}
				for text, example in self.assign_examples(usable)
			]
			remaining -= len(senses)
			if senses:
				meanings.append(
					{
						"partOfSpeech": section.get("partOfSpeech", ""),
						"definitions": senses,
						"synonyms": [],
						"antonyms": [],
					}
				)
		return meanings

	def get_examples(self, sense):
		"""Every example a sense offers, in the order Wiktionary lists them."""
		examples = []
		for parsed in sense.get("parsedExamples", []):
			example = strip_html(parsed.get("example"))
			if example and example not in examples:
				examples.append(example)
		for raw in sense.get("examples", []):
			example = strip_html(raw)
			if example and example not in examples:
				examples.append(example)
		return examples

	def assign_examples(self, senses):
		"""Gives each sense one example, never repeating a sentence within the section.

		A heading sense pools every example belonging to the senses beneath it, so taking
		its first would steal the sentence from the sense that actually owns it. Anything
		that is some other sense's only example is therefore reserved for that sense, and
		a heading draws from whatever is left over.
		"""
		reserved = set()
		for text, examples in senses:
			if len(examples) == 1 and not self.is_heading(text):
				reserved.add(examples[0])
		assigned = []
		used = set()
		for text, examples in senses:
			chosen = ""
			# Reserved sentences are still fair game for the sense that owns them
			ownReserved = len(examples) == 1 and not self.is_heading(text)
			for example in examples:
				if example in used or (example in reserved and not ownReserved):
					continue
				chosen = example
				break
			# Repeating a sentence reads better than a sense with nothing to illustrate it,
			# so fall back to one already used rather than leaving this sense bare
			if not chosen and examples:
				chosen = examples[0]
			if chosen:
				used.add(chosen)
			assigned.append((text, chosen))
		return assigned

	def is_heading(self, text):
		"""Whether a sense only labels the senses nested beneath it, eg. "As a noun:"."""
		return text.endswith(":")


# Wikimedia hosts pronunciations as Ogg Vorbis or wave, neither of which the MCI player can
# handle (nothing shipped with NVDA decodes Ogg at all). It also generates an mp3 transcode
# of every audio file though, so those are used instead and the existing player is enough.
WIKTIONARY_MEDIA_LIST_URL = "https://en.wiktionary.org/api/rest_v1/page/media-list/"
COMMONS_TRANSCODED_URL = "https://upload.wikimedia.org/wikipedia/commons/transcoded/"
COMMONS_AUDIO_EXTENSIONS = (".ogg", ".wav", ".oga", ".flac")
# "En-us-cut.wav", "En-uk-cut.wav" and friends name their language and accent up front
COMMONS_LOCALE_RE = re.compile(r"^en-([a-z]{2})-", re.IGNORECASE)
# "LL-Q1860_(eng)-Vealhurl-cut.wav" names the contributor who recorded it, not an accent
COMMONS_CONTRIBUTOR_RE = re.compile(r"^LL-[^-]+-(.+)-[^-]+$")
# A Wiktionary page carries every language's recordings, so a lookup for an English word
# will happily offer the French pronunciation of it. Q1860 is English on Wikidata, which is
# how the Lingua Libre recordings identify themselves.
COMMONS_ENGLISH_RE = re.compile(r"^(en-[a-z]{2}-|LL-Q1860[_ ]?\(eng\)-)", re.IGNORECASE)


def commons_filename(title):
	"""The real Commons filename behind a media-list title.

	Commons stores spaces as underscores and capitalises the first letter, and the path is
	derived from the exact name, so a title like "File:en-us-hollow.ogg" has to become
	"En-us-hollow.ogg" or the URL is a 404.
	"""
	filename = title.split(":", 1)[-1].replace(" ", "_")
	return filename[:1].upper() + filename[1:]


def commons_transcoded_url(filename):
	"""URL of Wikimedia's mp3 transcode of a Commons audio file.

	Commons derives the path from the md5 of the filename, so this needs no API call.
	"""
	digest = hashlib.md5(filename.encode("utf-8")).hexdigest()
	quoted = quote(filename)
	return "{0}{1}/{2}/{3}/{3}.mp3".format(COMMONS_TRANSCODED_URL, digest[0], digest[:2], quoted)


def commons_audio_label(filename, usedLabels):
	locale = COMMONS_LOCALE_RE.match(filename)
	if locale:
		label = locale.group(1).upper()
	else:
		contributor = COMMONS_CONTRIBUTOR_RE.match(filename)
		# Contributor names are wiki usernames, so they arrive with underscores for spaces
		# and often a parenthesised account name that adds nothing when spoken
		# translators: fallback label for a pronunciation audio button when neither an accent
		# nor a contributor could be determined for the recording
		label = _("pronunciation")
		if contributor:
			name = re.sub(r"\s*\([^)]*\)", "", contributor.group(1).replace("_", " ")).strip()
			label = name or label
	if label in usedLabels:
		usedLabels[label] += 1
		label = "{0} ({1})".format(label, usedLabels[label])
	else:
		usedLabels[label] = 1
	return label


def get_commons_audio(word):
	"""Pronunciation recordings for a word that NVDA can actually play.

	Returns (label, url) pairs, empty when there are none or the lookup fails. Audio is a
	nicety, so failures here are logged and never spoken.
	"""
	try:
		req = Request(WIKTIONARY_MEDIA_LIST_URL + quote(word), headers=definitions.wikimedia_headers())
		response = definitions.read_response(definitions.urlopen_with_retry(req, timeout=10))
		items = json.loads(response).get("items", [])
	except Exception as e:
		log.debug(f"Unable to list Commons audio for {word!r}: {e}")
		return []
	usedLabels = {}
	audio = []
	for item in items:
		if item.get("type") != "audio":
			continue
		filename = commons_filename(item.get("title", ""))
		if not filename.lower().endswith(COMMONS_AUDIO_EXTENSIONS):
			continue
		if not COMMONS_ENGLISH_RE.match(filename):
			continue
		audio.append((commons_audio_label(filename, usedLabels), commons_transcoded_url(filename)))
	return audio


PROVIDERS = (DictionaryApiProvider(), WiktionaryProvider())
DEFAULT_PROVIDER = PROVIDERS[0]
FALLBACK_PROVIDER = PROVIDERS[1]


def get_provider(name):
	for provider in PROVIDERS:
		if provider.name == name:
			return provider
	log.debug(f"Unknown definition source {name!r}, using {DEFAULT_PROVIDER.name}")
	return DEFAULT_PROVIDER
