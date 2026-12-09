import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import format_datetime, parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

FEED_URL = (
	"https://fetchrss.com/feed/"
	"1xZY2R2yp03O1xZY263v13SE.rss"
)

FEED_TITLE = "Dragon Traveler Gift Codes"
FEED_LINK = "https://www.facebook.com/dragontravelerofficial"
FEED_DESCRIPTION = "Recent Dragon Traveler gift-code posts."

GIFT_CODE_PATTERN = re.compile(
	r"gift\s*code\s*:\s*([A-Za-z0-9_-]+)",
	re.IGNORECASE,
)

FACEBOOK_HOSTS = {
	"facebook.com",
	"www.facebook.com",
	"m.facebook.com",
}


# ---------------------------------------------------------------------------
# FetchRSS HTML-to-text conversion
# ---------------------------------------------------------------------------

class DescriptionTextParser(HTMLParser):
	"""Convert FetchRSS's HTML descriptions into readable plain text."""

	BLOCK_TAGS = {
		"address", "article", "blockquote", "div", "footer", "h1", "h2",
		"h3", "h4", "h5", "h6", "li", "ol", "p", "section", "tr", "ul",
	}

	IGNORED_TAGS = {"iframe", "img", "script", "style"}

	def __init__(self):
		super().__init__(convert_charrefs=True)
		self.parts = []
		self.ignored_depth = 0

	def handle_starttag(self, tag, attrs):
		if tag in self.IGNORED_TAGS:
			self.ignored_depth += 1
			return

		if self.ignored_depth:
			return

		if tag == "br" or tag in self.BLOCK_TAGS:
			self._newline()

	def handle_startendtag(self, tag, attrs):
		if tag == "br":
			self._newline()

	def handle_endtag(self, tag):
		if tag in self.IGNORED_TAGS and self.ignored_depth:
			self.ignored_depth -= 1
			return

		if self.ignored_depth:
			return

		if tag in self.BLOCK_TAGS:
			self._newline()

	def handle_data(self, data):
		if self.ignored_depth:
			return

		text = unescape(data).replace("\xa0", " ")
		if text:
			self.parts.append(text)

	def _newline(self):
		if self.parts and self.parts[-1] != "\n":
			self.parts.append("\n")

	def get_text(self):
		text = "".join(self.parts)
		lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
		# FetchRSS appends a generator attribution to some descriptions. It is
		# feed metadata, not part of the original Facebook post.
		lines = [
			line for line in lines
			if not re.fullmatch(r"\(Feed generated with FetchRSS\)", line, re.IGNORECASE)
		]

		cleaned = []
		blank_pending = False
		for line in lines:
			if not line:
				if cleaned and not blank_pending:
					cleaned.append("")
				blank_pending = True
			else:
				cleaned.append(line)
				blank_pending = False

		while cleaned and not cleaned[0]:
			cleaned.pop(0)
		while cleaned and not cleaned[-1]:
			cleaned.pop()
		return "\n".join(cleaned)


def html_to_text(value):
	"""Convert an RSS HTML description to readable text, retaining line breaks."""
	parser = DescriptionTextParser()
	parser.feed(value or "")
	parser.close()
	return parser.get_text()


# ---------------------------------------------------------------------------
# FetchRSS retrieval and parsing
# ---------------------------------------------------------------------------

def fetch_url(url):
	"""Fetch a URL and return its decoded response body."""
	request = urllib.request.Request(
		url,
		headers={
			"User-Agent": "Mozilla/5.0 (compatible; DragonTravelerGiftFeed/1.0)",
			"Accept": "application/rss+xml, application/xml, text/xml, */*",
		},
	)

	with urllib.request.urlopen(request, timeout=30) as response:
		charset = response.headers.get_content_charset() or "utf-8"
		return response.read().decode(charset)


def parse_feed(feed_xml):
	"""Parse FetchRSS RSS 2.0 XML and return channel metadata and source items."""
	try:
		root = ET.fromstring(feed_xml)
	except ET.ParseError as error:
		raise ValueError(f"FetchRSS returned invalid XML: {error}") from error

	if root.tag != "rss" or root.get("version") != "2.0":
		raise ValueError("FetchRSS document is not an RSS 2.0 feed.")

	channel = root.find("channel")
	if channel is None:
		raise ValueError("RSS channel element was not found.")

	metadata = {
		"title": channel.findtext("title"),
		"link": channel.findtext("link"),
		"description": channel.findtext("description"),
		"last_build_date": channel.findtext("lastBuildDate"),
	}

	items = channel.findall("item")
	if not items:
		raise ValueError("FetchRSS feed contains no source items.")

	return metadata, items


# ---------------------------------------------------------------------------
# Source normalisation
# ---------------------------------------------------------------------------

def extract_gift_code(message):
	"""Return the first gift code found in a post's readable text."""
	match = GIFT_CODE_PATTERN.search(message or "")
	return match.group(1) if match else None


def normalise_publication_date(value):
	"""Convert an RFC 2822 source date into UTC ISO-8601."""
	if not value:
		raise ValueError("Post is missing its publication timestamp.")

	try:
		published = parsedate_to_datetime(value)
	except (TypeError, ValueError, OverflowError) as error:
		raise ValueError(
			f"Invalid RSS publication timestamp: {value!r}"
		) from error

	if published.tzinfo is None or published.utcoffset() is None:
		raise ValueError(
			f"Publication timestamp has no timezone offset: {value!r}"
		)

	return (
		published.astimezone(timezone.utc)
		.isoformat()
		.replace("+00:00", "Z")
	)


def validate_facebook_url(url):
	"""Require a valid HTTPS Facebook post URL."""
	if not url:
		raise ValueError("Post is missing its original Facebook URL.")

	parsed = urlparse(url)
	if parsed.scheme != "https" or parsed.hostname not in FACEBOOK_HOSTS:
		raise ValueError(f"Not a recognised HTTPS Facebook URL: {url}")

	return url


def normalise_post(item):
	"""Convert one FetchRSS item into a normalised Facebook source record."""
	source_id = (item.findtext("guid") or "").strip()
	if not source_id:
		raise ValueError("Post is missing its Facebook GUID.")

	# FetchRSS marks these Facebook identifiers as non-permalink GUIDs.
	# Preserve the complete value as the stable source identity.
	link = validate_facebook_url((item.findtext("link") or "").strip())

	raw_date = (item.findtext("pubDate") or "").strip()
	published = normalise_publication_date(raw_date)

	raw_description = item.findtext("description") or ""
	message = html_to_text(raw_description)

	# Some Facebook entries are image-only and legitimately have no readable
	# description. They remain valid source records but cannot contain a code.

	creator = (item.findtext("{http://purl.org/dc/elements/1.1/}creator") or "").strip()
	title = (item.findtext("title") or "").strip()

	return {
		"id": source_id,
		"source_id": source_id,
		"text": message,
		"url": link,
		"published": published,
		"published_source": raw_date,
		"author": creator,
		"platform": "Facebook",
		"source_title": title,
		"gift_code": extract_gift_code(message),
	}


def normalise_feed(source_items):
	"""Normalise every source item; malformed records fail the feed audit."""
	normalised = []

	for index, item in enumerate(source_items, start=1):
		try:
			normalised.append(normalise_post(item))
		except (AttributeError, KeyError, TypeError, ValueError) as error:
			raise ValueError(
				f"Could not normalise Facebook post #{index}: {error}"
			) from error

	return normalised


# ---------------------------------------------------------------------------
# Source validation
# ---------------------------------------------------------------------------

def validate_feed(posts, expected_count=None):
	"""
	Validate all Facebook source records.

	A post without a gift code is valid source content and is counted, not
	treated as an error. Only code-bearing posts are passed to RSS generation.
	"""
	errors = []
	warnings = []
	seen_ids = {}
	seen_urls = {}
	gift_code_count = 0
	missing_code_count = 0

	if not posts:
		errors.append("No posts were extracted from the FetchRSS feed.")

	required_fields = (
		"id", "source_id", "url", "published",
		"published_source", "author", "platform",
	)

	for index, post in enumerate(posts, start=1):
		label = f"Record #{index}"

		if not isinstance(post, dict):
			errors.append(f"{label}: record is not an object/dictionary.")
			continue

		for field in required_fields:
			value = post.get(field)
			if value is None or (isinstance(value, str) and not value.strip()):
				errors.append(f"{label}: required field '{field}' is missing.")

		post_id = post.get("id")
		if post_id:
			if post_id in seen_ids:
				errors.append(
					f"{label}: duplicate Facebook GUID {post_id!r} "
					f"(also record #{seen_ids[post_id]})."
				)
			else:
				seen_ids[post_id] = index

		url = post.get("url")
		if url:
			try:
				validate_facebook_url(url)
			except ValueError as error:
				errors.append(f"{label}: {error}")

			if url in seen_urls:
				warnings.append(
					f"{label}: duplicate Facebook post URL "
					f"(also record #{seen_urls[url]})."
				)
			else:
				seen_urls[url] = index

		published = post.get("published")
		published_source = post.get("published_source")

		if published:
			try:
				parsed_published = datetime.fromisoformat(
					published.replace("Z", "+00:00")
				)
				if (
					parsed_published.tzinfo is None
					or parsed_published.utcoffset() is None
				):
					raise ValueError("timestamp has no timezone")
				if parsed_published.utcoffset().total_seconds() != 0:
					warnings.append(
						f"{label}: normalised publication timestamp is not UTC."
					)
			except (AttributeError, TypeError, ValueError) as error:
				errors.append(
					f"{label}: invalid normalised publication timestamp "
					f"{published!r}: {error}."
				)

		if published_source:
			try:
				expected_published = normalise_publication_date(published_source)
				if published and expected_published != published:
					errors.append(
						f"{label}: normalised timestamp does not match source timestamp."
					)
			except (TypeError, ValueError) as error:
				errors.append(
					f"{label}: invalid source publication timestamp "
					f"{published_source!r}: {error}."
				)

		text = post.get("text") or ""
		stored_code = post.get("gift_code")

		if isinstance(text, str):
			extracted_code = extract_gift_code(text)

			if extracted_code is None:
				missing_code_count += 1
				if stored_code is not None:
					errors.append(
						f"{label}: stored gift code {stored_code!r}, "
						"but no gift code was found in the post text."
					)
			else:
				gift_code_count += 1
				if stored_code != extracted_code:
					errors.append(
						f"{label}: stored gift code {stored_code!r} "
						f"does not match extracted code {extracted_code!r}."
					)

				if not re.fullmatch(r"[A-Za-z0-9_-]+", extracted_code):
					errors.append(
						f"{label}: extracted gift code contains unsupported "
						f"characters: {extracted_code!r}."
					)

	if expected_count is not None and expected_count != len(posts):
		warnings.append(
			f"FetchRSS channel contains {expected_count} items, but "
			f"{len(posts)} records were normalised."
		)

	stats = {
		"records": len(posts),
		"unique_facebook_ids": len(seen_ids),
		"unique_facebook_urls": len(seen_urls),
		"gift_codes": gift_code_count,
		"posts_without_gift_codes": missing_code_count,
	}
	return errors, warnings, stats


# ---------------------------------------------------------------------------
# RSS generation
# ---------------------------------------------------------------------------

def build_rss_xml(posts):
	"""Build an RSS 2.0 XML document from gift-code Facebook records."""
	posts = sorted(
		posts,
		key=lambda post: (post["published"], post["id"]),
		reverse=True,
	)

	rss = ET.Element("rss", {"version": "2.0"})
	channel = ET.SubElement(rss, "channel")

	ET.SubElement(channel, "title").text = FEED_TITLE
	ET.SubElement(channel, "link").text = FEED_LINK
	ET.SubElement(channel, "description").text = FEED_DESCRIPTION
	ET.SubElement(channel, "lastBuildDate").text = format_datetime(
		datetime.now(timezone.utc),
		usegmt=True,
	)

	for post in posts:
		item = ET.SubElement(channel, "item")
		code = post["gift_code"]

		ET.SubElement(item, "title").text = (
			f"Dragon Traveler Gift Code: {code}"
		)
		ET.SubElement(item, "description").text = post["text"]
		ET.SubElement(item, "link").text = post["url"]

		# Prefix the Facebook GUID to make its source identity explicit.
		guid = f"facebook:{post['id']}"
		ET.SubElement(
			item,
			"guid",
			{"isPermaLink": "false"},
		).text = guid

		published = datetime.fromisoformat(
			post["published"].replace("Z", "+00:00")
		)
		ET.SubElement(item, "pubDate").text = format_datetime(
			published.astimezone(timezone.utc),
			usegmt=True,
		)

	ET.indent(rss, space="  ")
	return ET.tostring(
		rss,
		encoding="utf-8",
		xml_declaration=True,
	)


# ---------------------------------------------------------------------------
# Generated RSS validation
# ---------------------------------------------------------------------------

def validate_rss_xml(rss_xml, expected_posts):
	"""Validate the generated RSS structure and every output item."""
	checks = []

	def add_check(name, status, detail):
		checks.append({"name": name, "status": status, "detail": detail})

	try:
		root = ET.fromstring(rss_xml)
	except (ET.ParseError, TypeError, ValueError) as error:
		add_check("XML syntax", "FAIL", f"Unable to parse XML: {error}")
		return {"checks": checks}

	add_check("XML syntax", "PASS", "Generated document parsed successfully")

	if root.tag == "rss" and root.get("version") == "2.0":
		add_check("RSS structure", "PASS", "RSS root element and version 2.0 confirmed")
	else:
		add_check("RSS structure", "FAIL", "RSS root element or version is incorrect")

	channel = root.find("channel")
	if channel is None:
		add_check("Channel metadata", "FAIL", "RSS channel element is missing")
		return {"checks": checks}

	expected_channel = {
		"title": FEED_TITLE,
		"link": FEED_LINK,
		"description": FEED_DESCRIPTION,
	}
	metadata_errors = [
		f"{field} is missing or incorrect"
		for field, expected in expected_channel.items()
		if channel.findtext(field) != expected
	]
	if metadata_errors:
		add_check("Channel metadata", "FAIL", "; ".join(metadata_errors))
	else:
		add_check("Channel metadata", "PASS", "All required channel fields present and correct")

	last_build = channel.findtext("lastBuildDate")
	try:
		if not last_build:
			raise ValueError("lastBuildDate is missing")
		parsedate_to_datetime(last_build)
		add_check("Channel build timestamp", "PASS", f"Valid RSS date: {last_build}")
	except (TypeError, ValueError, OverflowError) as error:
		add_check("Channel build timestamp", "FAIL", str(error))

	items = channel.findall("item")
	if len(items) == len(expected_posts):
		add_check("RSS item count", "PASS", f"{len(items)} items generated as expected")
	else:
		add_check(
			"RSS item count", "FAIL",
			f"{len(items)} items generated; {len(expected_posts)} expected",
		)

	required_fields = ("title", "description", "link", "guid", "pubDate")
	missing = []
	for index, item in enumerate(items, start=1):
		for field in required_fields:
			if not (item.findtext(field) or "").strip():
				missing.append(f"Item #{index}: {field}")

	if missing:
		add_check("Required item fields", "FAIL", "Missing: " + ", ".join(missing))
	else:
		add_check(
			"Required item fields", "PASS",
			f"All {len(items) * len(required_fields)} required item fields present",
		)

	expected_order = sorted(
		expected_posts,
		key=lambda post: (post["published"], post["id"]),
		reverse=True,
	)

	comparisons = {
		"Title integrity": 0,
		"Description integrity": 0,
		"Original Facebook links": 0,
		"GUID integrity": 0,
		"Gift code integrity": 0,
		"Publication dates": 0,
	}
	actual_guids = []

	for index, item in enumerate(items):
		guid = item.findtext("guid") or ""
		actual_guids.append(guid)

		if index >= len(expected_order):
			continue

		expected = expected_order[index]
		if item.findtext("title") == f"Dragon Traveler Gift Code: {expected['gift_code']}":
			comparisons["Title integrity"] += 1
		if item.findtext("description") == expected["text"]:
			comparisons["Description integrity"] += 1
		if item.findtext("link") == expected["url"]:
			comparisons["Original Facebook links"] += 1
		if guid == f"facebook:{expected['id']}":
			comparisons["GUID integrity"] += 1
		if extract_gift_code(item.findtext("description") or "") == expected["gift_code"]:
			comparisons["Gift code integrity"] += 1

		try:
			actual_date = parsedate_to_datetime(item.findtext("pubDate"))
			expected_date = datetime.fromisoformat(
				expected["published"].replace("Z", "+00:00")
			)
			if (
				actual_date.tzinfo is not None
				and actual_date.utcoffset() is not None
				and actual_date.astimezone(timezone.utc)
				== expected_date.astimezone(timezone.utc).replace(microsecond=0)
			):
				comparisons["Publication dates"] += 1
		except (TypeError, ValueError, OverflowError):
			pass

	for name, matched in comparisons.items():
		if not expected_posts:
			add_check(name, "WARN", "No gift-code items available to compare")
		elif matched == len(expected_posts):
			add_check(name, "PASS", f"{matched}/{len(expected_posts)} items matched")
		else:
			add_check(
				name, "FAIL",
				f"{matched}/{len(expected_posts)} items matched",
			)

	if len(actual_guids) == len(set(actual_guids)):
		add_check("GUID uniqueness", "PASS", f"{len(actual_guids)} unique GUIDs found")
	else:
		add_check("GUID uniqueness", "FAIL", "Duplicate GUIDs found")

	expected_guids = [f"facebook:{post['id']}" for post in expected_order]
	if actual_guids == expected_guids:
		add_check("Newest-first ordering", "PASS", "All items appear in expected order")
	else:
		add_check("Newest-first ordering", "FAIL", "Generated item order differs from expected order")

	return {"checks": checks}


# ---------------------------------------------------------------------------
# Output and reporting
# ---------------------------------------------------------------------------

def write_rss_xml(rss_xml, output_path):
	"""Atomically replace the output only after a complete temporary write."""
	output_path = Path(output_path)
	output_path.parent.mkdir(parents=True, exist_ok=True)
	temp_path = output_path.with_name(output_path.name + ".tmp")

	try:
		temp_path.write_bytes(rss_xml)
		temp_path.replace(output_path)
	finally:
		if temp_path.exists():
			temp_path.unlink()


def print_feed_validation(errors, warnings, stats):
	"""Print a concise source-feed validation report."""
	print("\nVALIDATION")
	print("-" * 10)
	print(f"Records checked:             {stats['records']}")
	print(f"Unique Facebook GUIDs:       {stats['unique_facebook_ids']}")
	print(f"Unique Facebook URLs:        {stats['unique_facebook_urls']}")
	print(f"Gift codes found:            {stats['gift_codes']}")
	print(f"Posts without gift codes:    {stats['posts_without_gift_codes']}")
	print(f"Errors:                      {len(errors)}")
	print(f"Warnings:                    {len(warnings)}")

	if errors:
		print("\nERRORS")
		for error in errors:
			print(f"  [ERROR] {error}")

	if warnings:
		print("\nWARNINGS")
		for warning in warnings:
			print(f"  [WARN]  {warning}")

	if errors:
		print("\nValidation Result: Failed")
	elif warnings:
		print("\nValidation Result: Passed (with warnings)")
	else:
		print("\nValidation Result: Passed")


def print_xml_validation(report):
	"""Print XML validation checks and return the overall result."""
	checks = report["checks"]
	counts = {
		status: sum(check["status"] == status for check in checks)
		for status in ("PASS", "WARN", "FAIL")
	}

	if counts["FAIL"]:
		result = "Failed"
	elif counts["WARN"]:
		result = "Passed (with warnings)"
	else:
		result = "Passed"

	print("\nXML VALIDATION")
	print("-" * 14)
	for check in checks:
		label = f"[{check['status']}] {check['name']}:"
		print(f"{label:<40}{check['detail']}")

	print("\n" + "-" * 14)
	print(
		f"Checks: {len(checks)} | Passed: {counts['PASS']} | "
		f"Warnings: {counts['WARN']} | Failed: {counts['FAIL']}"
	)
	print(f"\nXML Validation: {result}")
	return result


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
	print("Dragon Traveler Facebook / FetchRSS feed generator")
	print("=" * 49)

	feed_xml = fetch_url(FEED_URL)
	feed_metadata, source_items = parse_feed(feed_xml)
	posts = normalise_feed(source_items)

	print("Feed retrieval and normalisation completed.")
	print(f"Feed title: {feed_metadata.get('title') or '(not supplied)'}")
	print(f"Source items extracted: {len(source_items)}")
	print(f"Source records normalised: {len(posts)}")

	if posts:
		dates = [post["published"] for post in posts]
		print(f"Publication range: {min(dates)} to {max(dates)}")

	errors, warnings, stats = validate_feed(posts, len(source_items))
	print_feed_validation(errors, warnings, stats)

	if errors:
		raise SystemExit(1)

	# No-code source posts are valid, but must not become RSS gift-code items.
	gift_code_posts = [post for post in posts if post["gift_code"]]

	# Protect the last known-good output from being replaced by an empty feed.
	if not gift_code_posts:
		print(
			"\n[ERROR] No gift-code posts were found. "
			"Existing RSS output has been left untouched."
		)
		raise SystemExit(1)

	print(f"\nGift-code posts selected for RSS: {len(gift_code_posts)}")

	rss_xml = build_rss_xml(gift_code_posts)
	xml_report = validate_rss_xml(rss_xml, gift_code_posts)
	xml_result = print_xml_validation(xml_report)

	if any(check["status"] == "FAIL" for check in xml_report["checks"]):
		raise SystemExit(1)

	if xml_result == "Passed (with warnings)":
		print("\nPublication permitted, review warnings.")

	# Write the validated RSS feed to disk.
	output_path = (
		Path(__file__).resolve().parent
		/ "FetchRSS"
		/ "dt-facebook.xml"
	)
	write_rss_xml(rss_xml, output_path)

	print("\nRSS OUTPUT")
	print("----------")
	print(f"File: {output_path}")
	print(f"Size: {output_path.stat().st_size:,} bytes")
	print("RSS feed written successfully.")


if __name__ == "__main__":
	try:
		main()
	except Exception as error:
		print(
			f"ERROR: {type(error).__name__}: {error}",
			file=sys.stderr,
		)
		sys.exit(1)
