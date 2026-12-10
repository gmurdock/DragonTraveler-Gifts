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


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# Juicer.io HTML-to-text conversion
# ---------------------------------------------------------------------------

class FeedParser(HTMLParser):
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


# ---------------------------------------------------------------------------
# Juicer.io retrieval and parsing
# ---------------------------------------------------------------------------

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
	parser = FeedParser()
	parser.feed(feed_html)
	parser.close()

	if parser.feed_metadata is None:
		raise ValueError("Juicer feed metadata was not found.")

	return parser.feed_metadata, parser.posts


# ---------------------------------------------------------------------------
# Source normalisation
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# Source validation
# ---------------------------------------------------------------------------

def validate_feed(posts, expected_count=None):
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


# ---------------------------------------------------------------------------
# RSS generation
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# Generated RSS validation
# ---------------------------------------------------------------------------

def validate_rss_xml(rss_xml, expected_posts):
	"""
	Validate generated RSS XML and return structured diagnostic results.

	Each check returns a name, status (PASS/WARN/FAIL), and detail.
	The overall result is derived from the individual check statuses.
	"""
	checks = []

	def add_check(name, status, detail):
		checks.append({
			"name": name,
			"status": status,
			"detail": detail,
		})

	def comparison_check(name, matched, checked, total):
		if checked == 0:
			add_check(
				name,
				"WARN",
				"No corresponding items available to check"
			)
		elif matched != checked:
			add_check(
				name,
				"FAIL",
				f"{matched}/{checked} checked items matched - "
				f"{checked - matched} mismatch(es)"
			)
		elif checked < total:
			add_check(
				name,
				"WARN",
				f"{matched}/{checked} available items matched - "
				f"only {checked}/{total} expected items could be checked"
			)
		else:
			add_check(
				name,
				"PASS",
				f"{matched}/{total} items matched"
			)

	# Parse the generated XML.
	try:
		root = ET.fromstring(rss_xml)
	except (ET.ParseError, TypeError, ValueError) as error:
		add_check(
			"XML syntax",
			"FAIL",
			f"Unable to parse XML: {error}"
		)
		return {"checks": checks}

	add_check(
		"XML syntax",
		"PASS",
		"Generated document parsed successfully"
	)

	# Check RSS root element and version.
	root_valid = root.tag == "rss"
	version_valid = root.get("version") == "2.0"

	if root_valid and version_valid:
		add_check(
			"RSS structure",
			"PASS",
			"RSS root element and version 2.0 confirmed"
		)
	else:
		details = []
		if not root_valid:
			details.append(f"Unexpected root element: {root.tag}")
		if not version_valid:
			details.append("RSS version is not 2.0")

		add_check(
			"RSS structure",
			"FAIL",
			" ".join(details)
		)

	# Find the channel.
	channel = root.find("channel")

	if channel is None:
		add_check(
			"Channel metadata",
			"FAIL",
			"RSS channel element is missing"
		)

		for name in (
			"Channel build timestamp",
			"RSS item count",
			"Required item fields",
			"Title integrity",
			"Description integrity",
			"Original post links",
			"GUID integrity",
			"Gift code integrity",
			"Publication dates",
			"GUID uniqueness",
			"Newest-first ordering",
		):
			add_check(name, "WARN", "Check skipped: channel unavailable")

		return {"checks": checks}

	# Check required channel metadata.
	expected_channel = {
		"title": "Dragon Traveler Gift Codes",
		"link": "https://x.com/dragon_traveler",
		"description": "Recent Dragon Traveler gift-code posts.",
	}

	metadata_errors = []

	for field, expected_value in expected_channel.items():
		actual_value = channel.findtext(field)

		if not actual_value or not actual_value.strip():
			metadata_errors.append(f"{field} is missing or empty")
		elif actual_value != expected_value:
			metadata_errors.append(f"{field} does not match expected value")

	if metadata_errors:
		add_check(
			"Channel metadata",
			"FAIL",
			" ".join(metadata_errors)
		)
	else:
		add_check(
			"Channel metadata",
			"PASS",
			"All required channel fields present and correct"
		)

	# Validate channel build timestamp.
	last_build = channel.findtext("lastBuildDate")

	if not last_build or not last_build.strip():
		add_check(
			"Channel build timestamp",
			"FAIL",
			"lastBuildDate is missing or empty"
		)
	else:
		try:
			parsedate_to_datetime(last_build)
			add_check(
				"Channel build timestamp",
				"PASS",
				f"Valid RSS date: {last_build}"
			)
		except (TypeError, ValueError, OverflowError) as error:
			add_check(
				"Channel build timestamp",
				"FAIL",
				f"Invalid lastBuildDate: {error}"
			)

	# Retrieve and count generated items.
	items = channel.findall("item")
	expected_count = len(expected_posts)
	actual_count = len(items)

	if actual_count == expected_count:
		add_check(
			"RSS item count",
			"PASS",
			f"{actual_count} items generated: {expected_count} expected"
		)
	else:
		add_check(
			"RSS item count",
			"FAIL",
			f"{actual_count} items generated: {expected_count} expected"
		)

	# Check mandatory fields across every generated item.
	required_fields = (
		"title",
		"description",
		"link",
		"guid",
		"pubDate",
	)

	present_fields = 0
	total_fields = actual_count * len(required_fields)
	missing_fields = []

	for index, item in enumerate(items, start=1):
		for field in required_fields:
			element = item.find(field)

			if element is not None and (element.text or "").strip():
				present_fields += 1
			else:
				missing_fields.append(f"Item #{index}: {field}")

	if not missing_fields:
		add_check(
			"Required item fields",
			"PASS",
			f"{present_fields}/{total_fields} required fields present"
		)
	else:
		add_check(
			"Required item fields",
			"FAIL",
			f"{present_fields}/{total_fields} required fields present - "
			"Missing: " + ", ".join(missing_fields)
		)

	# Compare generated items with their original source records.
	expected_order = sorted(
		expected_posts,
		key=lambda post: (post["published"], post["id"]),
		reverse=True
	)

	comparisons = {
		"Title integrity": 0,
		"Description integrity": 0,
		"Original post links": 0,
		"GUID integrity": 0,
		"Gift code integrity": 0,
		"Publication dates": 0,
	}

	checked = 0
	actual_guids = []

	for index, item in enumerate(items, start=1):
		guid = item.findtext("guid") or ""

		if guid:
			actual_guids.append(guid)

		if index > len(expected_order):
			continue

		expected = expected_order[index - 1]
		checked += 1

		title = item.findtext("title") or ""
		description = item.findtext("description") or ""
		link = item.findtext("link") or ""
		pub_date = item.findtext("pubDate") or ""

		expected_title = (
			f"Dragon Traveler Gift Code: {expected['gift_code']}"
		)

		if title == expected_title:
			comparisons["Title integrity"] += 1

		if description == expected["text"]:
			comparisons["Description integrity"] += 1

		if link == expected["url"]:
			comparisons["Original post links"] += 1

		expected_guid = (
			f"https://x.com/dragon_traveler/status/{expected['id']}"
		)

		if guid == expected_guid:
			comparisons["GUID integrity"] += 1

		if extract_gift_code(description) == expected["gift_code"]:
			comparisons["Gift code integrity"] += 1

		if pub_date:
			try:
				actual_date = parsedate_to_datetime(pub_date)
				expected_date = datetime.fromisoformat(
					expected["published"].replace("Z", "+00:00")
				)

				if (
					actual_date.tzinfo is not None
					and actual_date.utcoffset() is not None
					and actual_date.replace(microsecond=0)
					== expected_date.replace(microsecond=0)
				):
					comparisons["Publication dates"] += 1

			except (TypeError, ValueError, OverflowError):
				pass

	for name, matched in comparisons.items():
		comparison_check(
			name,
			matched,
			checked,
			expected_count
		)

	# Check GUID uniqueness.
	unique_guids = len(set(actual_guids))

	if len(actual_guids) == unique_guids:
		add_check(
			"GUID uniqueness",
			"PASS",
			f"{unique_guids} unique GUIDs found"
		)
	else:
		add_check(
			"GUID uniqueness",
			"FAIL",
			f"{len(actual_guids)} GUIDs found - "
			f"{unique_guids} unique, "
			f"{len(actual_guids) - unique_guids} duplicate(s)"
		)

	# Check newest-first ordering.
	if actual_count != expected_count:
		add_check(
			"Newest-first ordering",
			"WARN",
			"Ordering not checked because the item count differs"
		)
	else:
		expected_guids = [
			f"https://x.com/dragon_traveler/status/{post['id']}"
			for post in expected_order
		]

		if actual_guids == expected_guids:
			add_check(
				"Newest-first ordering",
				"PASS",
				"All items appear in the expected order"
			)
		else:
			add_check(
				"Newest-first ordering",
				"FAIL",
				"Generated item order differs from expected order"
			)

	return {"checks": checks}


# ---------------------------------------------------------------------------
# Output and reporting
# ---------------------------------------------------------------------------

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


def print_feed_validation(errors, warnings, stats):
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
		print("\nValidation Result: Failed")
	elif warnings:
		print("\nValidation Result: Passed (with warnings)")
	else:
		print("\nValidation Result: Passed")


def print_xml_validation(report):
	"""Print the individual XML validation results and overall outcome."""
	checks = report["checks"]

	counts = {
		"PASS": sum(c["status"] == "PASS" for c in checks),
		"WARN": sum(c["status"] == "WARN" for c in checks),
		"FAIL": sum(c["status"] == "FAIL" for c in checks),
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
		f"Checks: {len(checks)} | "
		f"Passed: {counts['PASS']} | "
		f"Warnings: {counts['WARN']} | "
		f"Failed: {counts['FAIL']}"
	)
	print(f"\nXML Validation: {result}")

	return result


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
	embed_script = fetch_url(EMBED_URL)
	feed_url = discover_feed_url(embed_script)
	feed_html = fetch_url(feed_url)

	feed_metadata, source_posts = parse_feed(feed_html)
	posts = normalise_feed(source_posts)

	expected_posts = feed_metadata.get("totalPosts")
	feed_id = feed_metadata.get("feedId")
	print("Feed retrieval and normalisation completed.")
	print(f"Feed ID: {feed_id}")
	print(f"Posts extracted: {len(source_posts)}")
	print(f"Posts normalised: {len(posts)}")

	if posts:
		dates = [post["published"] for post in posts]
		print(f"Publication range: {min(dates)} to {max(dates)}")

	errors, warnings, stats = validate_feed(posts, expected_posts)
	print_feed_validation(errors, warnings, stats)

	if errors:
		raise SystemExit(1)

	# Generate the RSS document in memory.
	rss_xml = build_rss_xml(posts)

	# Validate the generated XML before allowing publication.
	xml_report = validate_rss_xml(rss_xml, posts)
	xml_result = print_xml_validation(xml_report)

	if any(
		check["status"] == "FAIL"
		for check in xml_report["checks"]
	):
		raise SystemExit(1)

	if xml_result == "Passed (with warnings)":
		print("\nPublication permitted, review warnings.")

	# Write the validated RSS feed to disk.
	output_path = (
		Path(__file__).resolve().parent
		/ "docs"
		/ "dt-twitter.xml"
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
