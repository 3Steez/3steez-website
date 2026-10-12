#!/usr/bin/env python3
"""Post to LinkedIn from the command line.

Needs one thing: an access token in the LINKEDIN_ACCESS_TOKEN environment
variable. Everything else is handled here.

  Check the token works:   ./linkedin_post.py --check
  See what would be sent:  ./linkedin_post.py --text-file post.txt --dry-run
  Post text only:          ./linkedin_post.py --text-file post.txt
  Post with an image:      ./linkedin_post.py --text-file post.txt --image pic.png
"""

import argparse
import json
import mimetypes
import os
import sys
import urllib.error
import urllib.request

API = "https://api.linkedin.com"
# LinkedIn requires a YYYYMM version header. Bump this if the API complains
# about an unsupported version.
API_VERSION = "202609"

# LinkedIn's Posts API treats these as control characters in post text and
# wants them backslash-escaped. The backslashes are stripped before display.
NEEDS_ESCAPE = set(r"\|{}@[]()<>#*_~")


class LinkedInError(Exception):
    pass


def escape_commentary(text):
    return "".join("\\" + c if c in NEEDS_ESCAPE else c for c in text)


def request(method, url, token, body=None, raw_body=None, content_type=None,
            extra_headers=None):
    headers = {
        "Authorization": "Bearer " + token,
        "X-Restli-Protocol-Version": "2.0.0",
        "LinkedIn-Version": API_VERSION,
    }
    if extra_headers:
        headers.update(extra_headers)

    if raw_body is not None:
        data = raw_body
        if content_type:
            headers["Content-Type"] = content_type
    elif body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    else:
        data = None

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req) as resp:
            payload = resp.read()
            parsed = json.loads(payload) if payload.strip() else {}
            return parsed, dict(resp.headers)
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")
        raise LinkedInError(explain(e.code, detail)) from None
    except urllib.error.URLError as e:
        raise LinkedInError("Could not reach LinkedIn: %s" % e.reason) from None


def explain(status, detail):
    """Turn LinkedIn's error codes into something actionable."""
    hints = {
        401: "Token is expired or invalid. Generate a fresh one and update "
             "LINKEDIN_ACCESS_TOKEN.",
        403: "Token is valid but lacks permission. Your app needs the "
             "'Share on LinkedIn' product, which grants the w_member_social "
             "scope. Add it on the Products tab, then generate a NEW token "
             "(existing tokens don't pick up new scopes).",
        422: "LinkedIn rejected the post content. Usually an unescaped "
             "special character or a malformed image reference.",
        426: "API version header rejected. Edit API_VERSION in this file to a "
             "more recent YYYYMM value.",
        429: "Rate limited. LinkedIn caps posts per day per member; wait and "
             "retry.",
    }
    msg = "LinkedIn returned HTTP %d." % status
    if status in hints:
        msg += " " + hints[status]
    return msg + "\n\nFull response:\n" + detail


def get_author_urn(token):
    """Resolve the posting member's URN."""
    try:
        me, _ = request("GET", API + "/v2/userinfo", token)
        if me.get("sub"):
            return "urn:li:person:" + me["sub"], me.get("name")
    except LinkedInError:
        pass  # fall through to the older endpoint

    me, _ = request("GET", API + "/v2/me", token)
    if not me.get("id"):
        raise LinkedInError(
            "Could not determine who this token belongs to. The app is "
            "probably missing the 'Sign In with LinkedIn' product.")
    name = " ".join(
        p for p in (me.get("localizedFirstName"), me.get("localizedLastName"))
        if p)
    return "urn:li:person:" + me["id"], name or None


def upload_image(token, author_urn, path):
    """Three-step image upload: initialize, PUT bytes, return the image URN."""
    if not os.path.isfile(path):
        raise LinkedInError("Image not found: %s" % path)

    init, _ = request(
        "POST", API + "/rest/images?action=initializeUpload", token,
        body={"initializeUploadRequest": {"owner": author_urn}})
    value = init.get("value", {})
    upload_url = value.get("uploadUrl")
    image_urn = value.get("image")
    if not upload_url or not image_urn:
        raise LinkedInError("Upload initialize returned no URL:\n%s"
                            % json.dumps(init, indent=2))

    with open(path, "rb") as fh:
        blob = fh.read()
    ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
    request("PUT", upload_url, token, raw_body=blob, content_type=ctype)
    return image_urn


def build_post(author_urn, text, image_urn=None, alt_text="", escape=True):
    post = {
        "author": author_urn,
        "commentary": escape_commentary(text) if escape else text,
        "visibility": "PUBLIC",
        "distribution": {
            "feedDistribution": "MAIN_FEED",
            "targetEntities": [],
            "thirdPartyDistributionChannels": [],
        },
        "lifecycleState": "PUBLISHED",
        "isReshareDisabledByAuthor": False,
    }
    if image_urn:
        post["content"] = {"media": {"id": image_urn, "altText": alt_text}}
    return post


def main():
    ap = argparse.ArgumentParser(
        description="Post to LinkedIn.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__)
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--text", help="post copy as a string")
    src.add_argument("--text-file", help="file containing the post copy")
    ap.add_argument("--image", help="image to attach")
    ap.add_argument("--alt-text", default="", help="alt text for the image")
    ap.add_argument("--check", action="store_true",
                    help="verify the token and exit")
    ap.add_argument("--dry-run", action="store_true",
                    help="print the request instead of sending it")
    ap.add_argument("--no-escape", action="store_true",
                    help="skip escaping of LinkedIn control characters")
    args = ap.parse_args()

    token = os.environ.get("LINKEDIN_ACCESS_TOKEN", "").strip()
    if not token:
        sys.exit(
            "LINKEDIN_ACCESS_TOKEN is not set.\n\n"
            "Add it in the cloud environment settings (environment menu in "
            "the session title bar, then Edit), then start a new session.\n"
            "Don't paste the token into chat.")

    try:
        author_urn, name = get_author_urn(token)
    except LinkedInError as e:
        sys.exit(str(e))

    if args.check:
        print("Token works.")
        print("Posting as: %s" % (name or "(name not returned)"))
        print("Author URN: %s" % author_urn)
        print("\nNote: this confirms the token is valid, not that it can post."
              "\nPosting needs the w_member_social scope. Run a --dry-run, "
              "then a real post, to confirm.")
        return

    if not args.text and not args.text_file:
        sys.exit("Nothing to post. Pass --text or --text-file.")

    if args.text_file:
        try:
            with open(args.text_file, encoding="utf-8") as fh:
                text = fh.read().strip()
        except OSError as e:
            sys.exit("Could not read %s: %s" % (args.text_file, e))
    else:
        text = args.text.strip()

    if not text:
        sys.exit("Post copy is empty.")
    if len(text) > 3000:
        sys.exit("Post is %d characters. LinkedIn's limit is 3000." % len(text))

    if args.dry_run:
        preview = build_post(author_urn, text, image_urn=(
            "urn:li:image:<uploaded at send time>" if args.image else None),
            alt_text=args.alt_text, escape=not args.no_escape)
        print("Would POST to %s/rest/posts:\n" % API)
        print(json.dumps(preview, indent=2, ensure_ascii=False))
        if args.image:
            print("\nWould first upload: %s" % args.image)
        return

    try:
        image_urn = None
        if args.image:
            print("Uploading %s ..." % args.image)
            image_urn = upload_image(token, author_urn, args.image)

        post = build_post(author_urn, text, image_urn, args.alt_text,
                          escape=not args.no_escape)
        _, headers = request("POST", API + "/rest/posts", token, body=post)
    except LinkedInError as e:
        sys.exit(str(e))

    post_id = headers.get("x-restli-id") or headers.get("x-linkedin-id")
    print("Posted.")
    if post_id:
        print("https://www.linkedin.com/feed/update/%s/" % post_id)


if __name__ == "__main__":
    main()
