import json
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import format_datetime, parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
from pathlib import Path


EMBED_URL = (
	"https://www.juicer.io/embed/"
	"dragon_traveler/embed-code.js"
)

FEED_URL_PATTERN = re.compile(
	r"https://www\.juicer\.io/api/feeds/dragon_traveler\.html"
	r"\?origin=embed-code&v=[a-f0-9]+",
	re.IGNORECASE,
)

GIFT_CODE_PATTERN = re.compile(
	r"gift\s*code\s*:\s*([A-Za-z0-9_-]+)",
	re.IGNORECASE,
)

X_STATUS_PATTERN = re.compile(
	r"(?:https?://)?(?:www\.)?(?:x\.com|twitter\.com)/"
	r"[^/\s]+/status/(\d+)",
	re.IGNORECASE,
)


class JuicerFeedParser(HTMLParser):
	"""Extract feed metadata and post data from Juicer's feed HTML."""

	def __init__(self):
		super().__init__()
		self.feed_metadata = None
		self.posts = []
		self.current_post = None
		self.div_depth = 0

	def handle_starttag(self, tag, attrs):
		attrs = dict(attrs)
		classes = attrs.get("class", "").split()

		# The root feed metadata is distinguishable from Juicer's
		# image/media event properties by the presence of feedId.
		if "data-jcr-props" in attrs:
			try:
				props = json.loads(attrs["data-jcr-props"])
				if isinstance(props, dict) and "feedId" in props:
					self.feed_metadata = props
			except (ValueError, TypeError):
				pass

		# Each post card contains its JSON data and publication <time>.
		if tag == "div" and "jcr-post" in classes:
			self.current_post = {
				"data": None,
				"published": None,
			}
			self.div_depth = 1
			return

		if self.current_post is None:
			return

		if tag == "div":
			self.div_depth += 1

		if "data-post" in attrs:
			try:
				self.current_post["data"] = json.loads(attrs["data-post"])
			except (ValueError, TypeError):
				self.current_post["data"] = None

		if tag == "time" and attrs.get("datetime"):
			self.current_post["published"] = attrs["datetime"]

	def handle_endtag(self, tag):
		if self.current_post is None or tag != "div":
			return

		self.div_depth -= 1

		if self.div_depth == 0:
			self.posts.append(self.current_post)
			self.current_post = None


def fetch_url(url):
	"""Fetch a URL and return its UTF-8 response body."""
	request = urllib.request.Request(
		url,
		headers={"User-Agent": "Mozilla/5.0"},
	)

	with urllib.request.urlopen(request, timeout=30) as response:
		charset = response.headers.get_content_charset() or "utf-8"
		return response.read().decode(charset)


def discover_feed_url(embed_script):
	"""Find Juicer's current versioned HTML feed URL in its embed script."""
	match = FEED_URL_PATTERN.search(embed_script)

	if not match:
		raise ValueError("Could not discover the Juicer feed URL.")

	return match.group(0)


def parse_feed(feed_html):
	"""Parse Juicer feed HTML into metadata and post-level source records."""
	parser = JuicerFeedParser()
	parser.feed(feed_html)
	parser.close()

	if parser.feed_metadata is None:
		raise ValueError("Juicer feed metadata was not found.")

	return parser.feed_metadata, parser.posts


def extract_gift_code(message):
	"""Return the first gift code found in a post message, if present."""
	match = GIFT_CODE_PATTERN.search(message or "")
	return match.group(1) if match else None


def normalise_publication_date(value):
	"""Convert an ISO-8601 timestamp with timezone into UTC ISO-8601."""
	if not value:
		raise ValueError("Post is missing its publication timestamp.")

	try:
		published = datetime.fromisoformat(value.replace("Z", "+00:00"))
	except ValueError as error:
		raise ValueError(
			f"Invalid publication timestamp: {value!r}"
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


def normalise_post(post):
	"""
	Convert one Juicer post into a source-independent record.

	The original X status ID is used as the stable record ID where possible.
	Juicer's own ID is retained separately as source_id.
	"""
	data = post.get("data")

	if not isinstance(data, dict):
		raise ValueError("Post is missing valid embedded JSON data.")

	message = unescape(data.get("message") or "")
	url = data.get("full_url") or ""
	status_match = X_STATUS_PATTERN.search(url)
	status_id = status_match.group(1) if status_match else None

	if not url:
		raise ValueError("Post is missing its original post URL.")

	if not status_id:
		raise ValueError(
			f"Could not extract an X status ID from post URL: {url}"
		)

	source_id = data.get("id")
	if source_id is None:
		raise ValueError(f"Post {status_id} is missing its Juicer ID.")

	return {
		"id": status_id,
		"source_id": source_id,
		"text": message,
		"url": url,
		"published": normalise_publication_date(post.get("published")),
		"published_source": post["published"],
		"author": data.get("poster_name"),
		"platform": data.get("source_name"),
		"gift_code": extract_gift_code(message),
	}


def normalise_feed(source_posts):
	"""Normalise all extracted posts, failing clearly on malformed records."""
	normalised = []

	for index, post in enumerate(source_posts, start=1):
		try:
			normalised.append(normalise_post(post))
		except (KeyError, TypeError, ValueError) as error:
			raise ValueError(
				f"Could not normalise Juicer post #{index}: {error}"
			) from error

	return normalised


def build_rss_xml(posts):
	"""
	Build an RSS 2.0 XML document from normalised post records.

	Returns UTF-8 encoded XML bytes. Does not write to disk.
	"""
	# Sort newest first, with the X status ID as a deterministic
	# secondary key if two posts share the same publication time.
	posts = sorted(
		posts,
		key=lambda post: (
			post["published"],
			post["id"]
		),
		reverse=True
	)

	rss = ET.Element("rss", {"version": "2.0"})
	channel = ET.SubElement(rss, "channel")

	# Channel information
	ET.SubElement(channel, "title").text = "Dragon Traveler Gift Codes"
	ET.SubElement(channel, "link").text = "https://x.com/dragon_traveler"
	ET.SubElement(channel, "description").text = (
		"Recent Dragon Traveler gift-code posts."
	)

	# Timestamp for this RSS generation
	ET.SubElement(channel, "lastBuildDate").text = format_datetime(
		datetime.now(timezone.utc),
		usegmt=True
	)

	# Individual RSS items
	for post in posts:
		item = ET.SubElement(channel, "item")
		code = post["gift_code"]

		ET.SubElement(item, "title").text = (
			f"Dragon Traveler Gift Code: {code}"
		)
		ET.SubElement(item, "description").text = post["text"]
		ET.SubElement(item, "link").text = post["url"]

		# Stable publication identity based on the original X post.
		guid = f"https://x.com/dragon_traveler/status/{post['id']}"

		ET.SubElement(
			item,
			"guid",
			{"isPermaLink": "false"}
		).text = guid

		published = datetime.fromisoformat(
			post["published"].replace("Z", "+00:00")
		)

		ET.SubElement(item, "pubDate").text = format_datetime(
			published.astimezone(timezone.utc),
			usegmt=True
		)

	# Pretty-print XML for inspection
	ET.indent(rss, space="  ")

	return ET.tostring(
		rss,
		encoding="utf-8",
		xml_declaration=True
	)


def validate_rss_xml(rss_xml, expected_posts):
	"""
	Validate the structure and content integrity of the generated RSS XML.

	Compares the generated RSS items against the original normalised
	Juicer records.

	Returns a list of validation errors.
	"""
	errors = []

	# Check that the generated bytes form valid XML.
	try:
		root = ET.fromstring(rss_xml)
	except ET.ParseError as error:
		return [f"Invalid XML: {error}"]

	# Check the RSS root element.
	if root.tag != "rss":
		errors.append(f"Unexpected root element: {root.tag}")

	if root.get("version") != "2.0":
		errors.append("RSS version is not 2.0.")

	channel = root.find("channel")

	if channel is None:
		return errors + ["RSS channel element is missing."]

	# Check required channel metadata.
	expected_channel = {
		"title": "Dragon Traveler Gift Codes",
		"link": "https://x.com/dragon_traveler",
		"description": "Recent Dragon Traveler gift-code posts.",
		"lastBuildDate": None,
	}

	for field, expected_value in expected_channel.items():
		actual_value = channel.findtext(field)

		if not actual_value or not actual_value.strip():
			errors.append(f"Channel field '{field}' is missing or empty.")

		elif expected_value is not None and actual_value != expected_value:
			errors.append(
				f"Channel field '{field}' does not match the expected value."
			)

	# Check the channel build timestamp.
	last_build = channel.findtext("lastBuildDate")

	if last_build:
		try:
			parsedate_to_datetime(last_build)
		except (TypeError, ValueError, OverflowError) as error:
			errors.append(f"Invalid lastBuildDate: {error}")

	# Retrieve the generated RSS items.
	items = channel.findall("item")

	if len(items) != len(expected_posts):
		errors.append(
			f"Expected {len(expected_posts)} RSS items, "
			f"but found {len(items)}."
		)

	# Sort the original records using the same ordering as build_rss_xml().
	expected_order = sorted(
		expected_posts,
		key=lambda post: (
			post["published"],
			post["id"]
		),
		reverse=True
	)

	# Track GUIDs to detect duplicates in the generated feed.
	actual_guids = []

	# Check every generated RSS item.
	for index, item in enumerate(items, start=1):

		# Check mandatory RSS fields.
		required_fields = (
			"title",
			"description",
			"link",
			"guid",
			"pubDate",
		)

		for field in required_fields:
			element = item.find(field)

			if element is None or not (element.text or "").strip():
				errors.append(
					f"Item #{index}: field '{field}' is missing or empty."
				)

		# Only compare content when a corresponding source record
		# exists and the generated item has the necessary fields.
		if index > len(expected_order):
			continue

		expected = expected_order[index - 1]

		title = item.findtext("title") or ""
		description = item.findtext("description") or ""
		link = item.findtext("link") or ""
		guid = item.findtext("guid") or ""
		pub_date = item.findtext("pubDate") or ""

		# Check title integrity.
		expected_title = (
			f"Dragon Traveler Gift Code: {expected['gift_code']}"
		)

		if title != expected_title:
			errors.append(
				f"Item #{index}: unexpected title. "
				f"Expected '{expected_title}', found '{title}'."
			)

		# Check original X post URL.
		if link != expected["url"]:
			errors.append(
				f"Item #{index}: link does not match the original X post URL."
			)

		# Check stable GUID against the original X status ID.
		expected_guid = (
			f"https://x.com/dragon_traveler/status/{expected['id']}"
		)

		if guid != expected_guid:
			errors.append(
				f"Item #{index}: GUID does not match the original X status ID."
			)

		actual_guids.append(guid)

		# Check that the original post survives XML generation.
		if description != expected["text"]:
			errors.append(
				f"Item #{index}: description does not match "
				"the original post text."
			)

		# Check that the gift code survives XML generation.
		actual_code = extract_gift_code(description)

		if actual_code != expected["gift_code"]:
			errors.append(
				f"Item #{index}: gift code mismatch. "
				f"Expected '{expected['gift_code']}', "
				f"found '{actual_code}'."
			)

		# Check that the RSS publication date represents original timestamp.
		if pub_date:
			try:
				actual_date = parsedate_to_datetime(pub_date)

				expected_date = datetime.fromisoformat(
					expected["published"].replace("Z", "+00:00")
				)

				if (
					actual_date.tzinfo is None
					or actual_date.utcoffset() is None
				):
					errors.append(
						f"Item #{index}: publication date has no timezone."
					)

				elif (
					actual_date.replace(microsecond=0)
					!= expected_date.replace(microsecond=0)
				):
					errors.append(
						f"Item #{index}: publication date does not match "
						f"the original Juicer timestamp."
					)

			except (TypeError, ValueError, OverflowError) as error:
				errors.append(
					f"Item #{index}: invalid publication date: {error}"
				)

	# Check that every GUID is unique.
	if len(actual_guids) != len(set(actual_guids)):
		errors.append("Duplicate GUIDs found in the RSS feed.")

	# Check that items are in newest-first order.
	expected_guids = [
		f"https://x.com/dragon_traveler/status/{post['id']}"
		for post in expected_order
	]

	if actual_guids != expected_guids:
		errors.append(
			"RSS items are not in the expected newest-first order."
		)

	return errors


def write_rss_xml(rss_xml, output_path):
	"""
	Safely write the validated RSS XML to disk.

	Writes to a temporary file first, then replaces the destination
	only after the temporary write has completed successfully.
	"""
	output_path = Path(output_path)
	output_path.parent.mkdir(parents=True, exist_ok=True)
	temp_path = output_path.with_name(output_path.name + ".tmp")

	try:
		temp_path.write_bytes(rss_xml)
		temp_path.replace(output_path)

	finally:
		if temp_path.exists():
			temp_path.unlink()


def validate_posts(posts, expected_count=None):
	"""Validate normalised records and return (errors, warnings, stats)."""
	errors = []
	warnings = []
	seen_ids = {}
	seen_source_ids = {}
	gift_code_count = 0
	missing_code_count = 0

	if not posts:
		errors.append("No posts were extracted from the Juicer feed.")

	required_fields = (
		"id",
		"source_id",
		"text",
		"url",
		"published",
		"published_source",
		"author",
		"platform",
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
					f"{label}: duplicate X status ID {post_id} "
					f"(also record #{seen_ids[post_id]})."
				)
			else:
				seen_ids[post_id] = index

		source_id = post.get("source_id")
		if source_id is not None:
			source_key = str(source_id)
			if source_key in seen_source_ids:
				errors.append(
					f"{label}: duplicate Juicer source ID {source_key} "
					f"(also record #{seen_source_ids[source_key]})."
				)
			else:
				seen_source_ids[source_key] = index

		url = post.get("url")
		if url:
			match = X_STATUS_PATTERN.search(url)
			if not match:
				errors.append(
					f"{label}: URL is not a recognised X status URL: {url}"
				)
			elif post_id and match.group(1) != str(post_id):
				errors.append(
					f"{label}: X status ID in URL ({match.group(1)}) "
					f"does not match record ID ({post_id})."
				)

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
						f"{label}: normalised publication timestamp is not UTC: {published}"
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


		text = post.get("text")
		stored_code = post.get("gift_code")

		if isinstance(text, str):
			extracted_code = extract_gift_code(text)

			if extracted_code is None:
				missing_code_count += 1
				errors.append(
					f"{label}: no gift code found in post text."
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
						f"{label}: extracted gift code contains unsupported characters: "
						f"{extracted_code!r}."
					)


	if expected_count is not None and expected_count != len(posts):
		warnings.append(
			f"Juicer reports {expected_count} total posts, but "
			f"{len(posts)} records were normalised."
		)

	stats = {
		"records": len(posts),
		"unique_x_ids": len(seen_ids),
		"unique_juicer_ids": len(seen_source_ids),
		"gift_codes": gift_code_count,
		"posts_without_gift_codes": missing_code_count,
	}
	return errors, warnings, stats


def print_validation_report(errors, warnings, stats):
	"""Print a concise, readable validation report."""
	print("\nVALIDATION")
	print("-" * 10)
	print(f"Records checked:             {stats['records']}")
	print(f"Unique X status IDs:         {stats['unique_x_ids']}")
	print(f"Unique Juicer source IDs:    {stats['unique_juicer_ids']}")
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
		print("\nVALIDATION RESULT: FAILED")
	elif warnings:
		print("\nVALIDATION RESULT: PASSED WITH WARNINGS")
	else:
		print("\nVALIDATION RESULT: PASSED")


def main():
	embed_script = fetch_url(EMBED_URL)
	feed_url = discover_feed_url(embed_script)
	feed_html = fetch_url(feed_url)

	feed_metadata, source_posts = parse_feed(feed_html)
	posts = normalise_feed(source_posts)

	expected_posts = feed_metadata.get("totalPosts")
	feed_id = feed_metadata.get("feedId")
	print("Juicer feed retrieval and normalisation completed.")
	print(f"Feed ID: {feed_id}")
	print(f"Posts extracted: {len(source_posts)}")
	print(f"Posts normalised: {len(posts)}")

	if posts:
		dates = [post["published"] for post in posts]
		print(f"Publication range: {min(dates)} to {max(dates)}")

	errors, warnings, stats = validate_posts(posts, expected_posts)
	print_validation_report(errors, warnings, stats)

	if errors:
		raise SystemExit(1)

	# Generate the RSS document in memory.
	rss_xml = build_rss_xml(posts)

	# Validate the generated XML before allowing publication.
	rss_errors = validate_rss_xml(rss_xml, posts)

	print("\nXML VALIDATION")
	print("-" * 14)

	if rss_errors:
		for error in rss_errors:
			print(f"  [ERROR] {error}")

		print("\nXML VALIDATION: FAILED")
		raise SystemExit(1)

	print("XML structure:              VALID")
	print("Channel metadata:           VALID")
	print("RSS item count:             VALID")
	print("Required item fields:       VALID")
	print("GUID integrity:             VALID")
	print("Original post links:        VALID")
	print("Gift code integrity:        VALID")
	print("Publication dates:          VALID")
	print("Newest-first ordering:      VALID")
	print("GUID uniqueness:            VALID")

	print("\nXML VALIDATION: PASSED")

	# Write the validated RSS feed to disk.
	output_path = Path(__file__).resolve().parent / "docs" / "feed.xml"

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
