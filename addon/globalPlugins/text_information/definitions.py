# definitions.py
# Dictionary word definitions and pronunciation audio playback for the text information add-on.
# Uses the Free Dictionary API (https://dictionaryapi.dev/).
# Copyright (C) 2018 Carter Temm

from urllib.request import urlopen, Request
from urllib.parse import quote
from urllib.error import HTTPError, URLError

from logHandler import log
import gzip
import json
import ui
import tones
import threading
import queue
import time
import re
import os
import ctypes
import tempfile
import glob
import wx
import gui

# Duplicated from __init__.py's CHROME_UA to avoid a circular import between the two modules.
# dictionaryapi.dev returns 403 without a browser-like User-Agent
CHROME_UA = (
	"Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
	"AppleWebKit/537.36 (KHTML, like Gecko) "
	"Chrome/125.0.0.0 Safari/537.36"
)


# dictionaryapi.dev intermittently returns 5xx (usually 502) for requests its backend never
# handled. Retrying an idempotent GET is safe and hides the hiccup, which is what a browser
# effectively does for the API's own demo page.
RETRYABLE_STATUS_CODES = frozenset((500, 502, 503, 504))
RETRY_ATTEMPTS = 3
RETRY_BACKOFF = 0.4


# Wiktionary entries are large (69KB of markup for "be"), and Wikimedia serves them gzipped
# at about a seventh of that. urllib does not negotiate compression by itself.
GZIP_HEADERS = {"Accept-Encoding": "gzip"}


def wikimedia_headers():
	headers = {"User-Agent": WIKIMEDIA_UA}
	headers.update(GZIP_HEADERS)
	return headers


def read_response(response):
	"""Reads a response body, decompressing it when the server gzipped it."""
	data = response.read()
	if response.headers.get("Content-Encoding", "").lower() != "gzip":
		return data
	try:
		return gzip.decompress(data)
	except Exception as e:
		# Better to try parsing what arrived than to fail outright
		log.error(f"Unable to decompress gzipped response: {e}")
		return data


def report_failure(message, reportErrors=True, beep=True):
	"""Speaks a failure to the user, unless the caller asked to stay quiet.

	Callers trying several words or several sources use this to keep all but the final
	attempt silent, so the user hears one outcome rather than one per attempt.
	"""
	if not reportErrors:
		return
	if beep:
		tones.beep(150, 200)
	ui.message(message)


def urlopen_with_retry(req, timeout=10, attempts=RETRY_ATTEMPTS):
	"""Like urlopen, retrying transient server and connection failures.

	Raises the final exception once all attempts are exhausted.
	"""
	for attempt in range(1, attempts + 1):
		try:
			return urlopen(req, timeout=timeout)
		except HTTPError as h:
			if h.code not in RETRYABLE_STATUS_CODES or attempt == attempts:
				raise
			log.debug(f"Attempt {attempt} of {attempts} failed with HTTP {h.code}, retrying")
		except URLError as u:
			if attempt == attempts:
				raise
			log.debug(f"Attempt {attempt} of {attempts} failed with {u}, retrying")
		# Called from a background thread, so sleeping here never blocks speech or the UI
		time.sleep(RETRY_BACKOFF * attempt)


# The dictionary API returns its ordinary "No Definitions Found" 404 for words it simply
# has no entry for, which is indistinguishable from a word that does not exist. Wiktionary
# is consulted to tell those two apart, so we never claim a real word isn't a word.
# Keyed by language, so an "en" key means an actual English entry, not merely a page that
# happens to exist for some other language (eg. "cane", Italian for dog).
WIKTIONARY_DEFINITION_URL = "https://en.wiktionary.org/api/rest_v1/page/definition/"
# Wikimedia's user agent policy asks for an identifiable agent with a contact address
WIKIMEDIA_UA = "textInformation-NVDA-addon (https://github.com/cartertemm/text_information)"


def wiktionary_has_english_entry(word, timeout=5):
	"""Whether Wiktionary lists an English entry for a word.

	Returns True, False, or None when the check itself could not be completed.
	"""
	try:
		req = Request(WIKTIONARY_DEFINITION_URL + quote(word), headers=wikimedia_headers())
		response = read_response(urlopen(req, timeout=timeout))
	except HTTPError as h:
		if h.code == 404:
			return False
		log.debug(f"HTTPError verifying {word!r} against Wiktionary: {h}")
		return None
	except Exception as e:
		log.debug(f"Unable to verify {word!r} against Wiktionary: {e}")
		return None
	try:
		return "en" in json.loads(response)
	except (ValueError, TypeError) as e:
		log.debug(f"Unexpected Wiktionary response for {word!r}: {e}")
		return None


def fetch_word_entry(word, reportErrors=True):
	"""Looks a word up in the dictionary API, returning its first entry or None.

	With reportErrors False, failures are logged but not spoken, so a caller can try
	another form of the word without the user hearing an error for each attempt.
	"""
	# translators: error
	error = _("error")

	def report(message):
		report_failure(message, reportErrors)

	try:
		req = Request(
			"https://api.dictionaryapi.dev/api/v2/entries/en/" + quote(word),
			headers={"User-Agent": CHROME_UA},
		)
		response = urlopen_with_retry(req, timeout=10).read()
		# Parsed inside the try, because a request can succeed and still carry a body we
		# cannot use. The API has been seen returning an empty 200 while it is unwell.
		return json.loads(response)[0]
	except HTTPError as h:
		if h.code == 404:
			log.debug(f"No dictionary entry for word: {word}")
			# Verifying costs a request, so only bother when the outcome will be spoken
			if reportErrors and wiktionary_has_english_entry(word):
				log.error(f"Dictionary API has no entry for {word!r}, which Wiktionary lists as a word")
				# translators: message spoken when the word exists but the dictionary has no definition for it
				report(_("definition unavailable"))
			else:
				# translators: The message spoken when a word was not found.
				report(_("unable to find definition for word"))
		elif h.code in RETRYABLE_STATUS_CODES:
			log.error(f"Dictionary service unavailable for {word!r} after {RETRY_ATTEMPTS} attempts: {h}")
			# translators: message spoken when the dictionary service is temporarily unreachable
			report(_("dictionary service unavailable, please try again"))
		else:
			log.error(f"HTTPError fetching definition for {word!r}: {h}")
			report(error + ": " + str(h))
		return None
	except URLError as u:
		log.error(f"URLError fetching definition for {word!r}: {u}")
		# translators: message spoken when we can't connect (error with connection)
		error_connection = _("error making connection")
		if str(u).find("Errno 11001") > -1 or str(u).find("Errno 10060") > -1:
			report(error_connection)
		elif str(u).find("Errno 10061") > -1:
			# translators: message spoken when the connection is refused by our target
			report(_("error, connection refused by target"))
		else:
			report(error + ": " + str(u))
		return None
	except (ValueError, IndexError) as e:
		log.error(f"Unusable response body for {word!r}: {e}")
		# translators: message spoken when the word exists but the dictionary has no definition for it
		report(_("definition unavailable"))
		return None
	except Exception as e:
		log.error(f"Unexpected error fetching definition for {word!r}: {e}", exc_info=True)
		report(error + ": " + str(e))
		return None


def get_entry_phonetic(entry):
	phonetic = entry.get("phonetic")
	if phonetic:
		return phonetic
	for p in entry.get("phonetics", []):
		if p.get("text"):
			return p["text"]
	return None


# dictionaryapi.dev audio filenames end in hyphen-joined 2-letter locale
# codes (e.g. "hello-uk.mp3", "data-ie-uk-us.mp3");
# a leading number like the "1" in "read-1-uk.mp3" is not a locale code and is left out of the label.
AUDIO_LOCALE_TOKEN_RE = re.compile(r"^[a-z]{2}$")


def get_audio_label(audioUrl, phoneticText, usedLabels):
	stem = audioUrl.rsplit("/", 1)[-1].rsplit(".", 1)[0]
	tokens = stem.split("-")
	localeTokens = []
	while tokens and AUDIO_LOCALE_TOKEN_RE.match(tokens[-1]):
		localeTokens.insert(0, tokens.pop())
	# translators: fallback label for a pronunciation audio button when no locale
	# or phonetic transcription could be determined for it
	label = "/".join(t.upper() for t in localeTokens) if localeTokens else phoneticText or _("pronunciation")
	if label in usedLabels:
		usedLabels[label] += 1
		label = "{0} ({1})".format(label, usedLabels[label])
	else:
		usedLabels[label] = 1
	return label


def get_entry_audio(entry):
	seenUrls = set()
	usedLabels = {}
	audio = []
	for p in entry.get("phonetics", []):
		audioUrl = p.get("audio")
		# MCI ("type mpegvideo") only reliably decodes mp3. Skip other formats (eg. ogg)
		# I have never seen anything other than an mp3 from this API, so continuing should be fine
		if not audioUrl or not audioUrl.lower().endswith(".mp3") or audioUrl in seenUrls:
			continue
		seenUrls.add(audioUrl)
		audio.append((get_audio_label(audioUrl, p.get("text"), usedLabels), audioUrl))
	return audio


# Sources differ over whether definitions come with a trailing full stop. dictionaryapi.dev
# omits it, Wiktionary includes it, so appending our own separator unconditionally produces
# a doubled ".." for the latter.
SENTENCE_ENDING = tuple(".!?:;,")


def append_field(text, field):
	"""Appends a field to a definition, without doubling up sentence punctuation."""
	if text.endswith(SENTENCE_ENDING):
		return text + " " + field
	return text + ". " + field


def format_word_definition(definition, index):
	text = str(index) + ". " + definition["definition"]
	if definition.get("example"):
		# translators: label for an example sentence using a word
		text = append_field(text, _("example") + ": " + definition["example"])
	if definition.get("synonyms"):
		# translators: label for a list of synonyms
		text = append_field(text, _("synonyms") + ": " + ", ".join(definition["synonyms"]))
	if definition.get("antonyms"):
		# translators: label for a list of antonyms
		text = append_field(text, _("antonyms") + ": " + ", ".join(definition["antonyms"]))
	return text


def format_word_meaning(meaning):
	definitions = [
		format_word_definition(definition, index)
		for index, definition in enumerate(meaning.get("definitions", []), 1)
	]
	if meaning.get("synonyms"):
		definitions.append(_("synonyms") + ": " + ", ".join(meaning["synonyms"]))
	if meaning.get("antonyms"):
		definitions.append(_("antonyms") + ": " + ", ".join(meaning["antonyms"]))
	return meaning["partOfSpeech"] + ": " + " ".join(definitions)


# The MCI "mpegvideo" driver ties a device's teardown to the thread that opened it, so all
# open/play/close calls must happen from one persistent thread. A new thread per play would permanently lock the temp file as well.
AUDIO_MCI_ALIAS = "textInformationAudioPlayer"
AUDIO_TEMP_FILE_GLOB = os.path.join(tempfile.gettempdir(), "text_information_pronunciation*.mp3")
_audioQueue = queue.Queue()
# sentinel telling the worker to stop playback and clean up, without shutting the thread down
_AUDIO_STOP = object()
# Set by the plugin to a callable taking a word and returning replacement audio urls. Injected
# rather than imported, because the module that knows about other sources imports this one.
audio_fallback_resolver = None


def _remove_audio_temp_files():
	for path in glob.glob(AUDIO_TEMP_FILE_GLOB):
		try:
			os.remove(path)
		except OSError as e:
			log.debug(f"Unable to remove pronunciation temp file {path!r}: {e}")


def _download_audio(audioUrl):
	# Wikimedia asks for an identifiable agent, the dictionary API wants a browser one
	userAgent = WIKIMEDIA_UA if "wikimedia.org" in audioUrl else CHROME_UA
	req = Request(audioUrl, headers={"User-Agent": userAgent})
	return urlopen_with_retry(req, timeout=10).read()


def _fetch_audio(audioUrl, word):
	"""Downloads a recording, trying other sources for the word if that fails.

	Returns (data, url) or (None, None). A recording can be missing even when the source
	advertised it, as happens whenever the dictionary API's media host is unwell.
	"""
	try:
		return _download_audio(audioUrl), audioUrl
	except Exception as e:
		log.error(f"Error downloading pronunciation audio from {audioUrl!r}: {e}")
	if not word or not audio_fallback_resolver:
		return None, None
	try:
		alternatives = [url for url in audio_fallback_resolver(word) if url != audioUrl]
	except Exception as e:
		log.error(f"Error looking for alternative pronunciations of {word!r}: {e}", exc_info=True)
		return None, None
	for url in alternatives:
		try:
			data = _download_audio(url)
		except Exception as e:
			log.debug(f"Alternative pronunciation {url!r} also failed: {e}")
			continue
		log.debug(f"Playing alternative pronunciation of {word!r} from {url!r}")
		return data, url
	return None, None


def _audio_worker():
	winmm = ctypes.windll.winmm
	counter = 0
	while True:
		item = _audioQueue.get()
		if item is None or item is _AUDIO_STOP:
			winmm.mciSendStringW("close " + AUDIO_MCI_ALIAS, None, 0, None)
			_remove_audio_temp_files()
			if item is None:
				return
			continue
		audioUrl, word = item
		data, audioUrl = _fetch_audio(audioUrl, word)
		if data is None:
			tones.beep(150, 200)
			# translators: message spoken when a word's pronunciation cannot be played
			ui.message(_("pronunciation unavailable"))
			continue
		winmm.mciSendStringW("close " + AUDIO_MCI_ALIAS, None, 0, None)
		_remove_audio_temp_files()
		counter += 1
		tempPath = os.path.join(tempfile.gettempdir(), "text_information_pronunciation_{0}.mp3".format(counter))
		try:
			with open(tempPath, "wb") as f:
				f.write(data)
			winmm.mciSendStringW(
				'open "{0}" type mpegvideo alias {1}'.format(tempPath, AUDIO_MCI_ALIAS), None, 0, None
			)
			winmm.mciSendStringW("play " + AUDIO_MCI_ALIAS, None, 0, None)
		except Exception as e:
			log.error(f"Error playing pronunciation audio from {audioUrl!r}: {e}", exc_info=True)
			tones.beep(150, 200)


_audioThread = threading.Thread(target=_audio_worker, daemon=True)
_audioThread.start()


def play_audio_url(audioUrl, word=""):
	"""Queues a recording for playback. `word` allows falling back to another source."""
	_audioQueue.put((audioUrl, word))


def stop_audio_playback():
	_audioQueue.put(_AUDIO_STOP)


def shutdown_audio_worker():
	_audioQueue.put(None)


def make_audio_button_handler(audioUrl, word=""):
	def handler(event):
		play_audio_url(audioUrl, word)
	return handler


class WordAudioDialog(wx.Dialog):
	def __init__(self, parent, title, message, audioEntries, word=""):
		super().__init__(parent, title=title, style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
		sizer = wx.BoxSizer(wx.VERTICAL)
		textCtrl = wx.TextCtrl(self, value=message, style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_RICH)
		sizer.Add(textCtrl, proportion=1, flag=wx.EXPAND | wx.ALL, border=5)
		for label, audioUrl in audioEntries:
			# translators: label for a button that plays a pronunciation audio clip, {0} is the locale/variant
			button = wx.Button(self, label=_("Play {0}").format(label))
			button.Bind(wx.EVT_BUTTON, make_audio_button_handler(audioUrl, word))
			sizer.Add(button, flag=wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, border=5)
		closeButton = wx.Button(self, wx.ID_CLOSE)
		closeButton.Bind(wx.EVT_BUTTON, lambda evt: self.Close())
		sizer.Add(closeButton, flag=wx.ALIGN_RIGHT | wx.ALL, border=5)
		self.SetSizer(sizer)
		self.SetSize((500, 400))
		self.SetEscapeId(wx.ID_CLOSE)
		self.Bind(wx.EVT_CLOSE, self.onClose)
		textCtrl.SetFocus()

	def onClose(self, event):
		stop_audio_playback()
		gui.mainFrame.postPopup()
		self.Destroy()


def show_audio_browseable_message(message, title, audioEntries, word=""):
	dialog = WordAudioDialog(gui.mainFrame, title, message, audioEntries, word)
	gui.mainFrame.prePopup()
	dialog.Show()
