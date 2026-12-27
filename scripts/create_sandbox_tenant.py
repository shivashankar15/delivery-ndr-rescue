"""Create a new Dellivery TMS sandbox tenant key via the official API."""

import argparse
import json
import os
import urllib.request


def main() -> None:
    parser = argparse.ArgumentParser(description="Provision a Dellivery TMS sandbox tenant")
    parser.add_argument("--name", required=True, help="Tenant name")
    parser.add_argument(
        "--base-url",
        default=os.getenv("TMS_BASE_URL", "https://d2fx6o52qv8n2b.cloudfront.net"),
        help="TMS API base URL",
    )
    args = parser.parse_args()

    url = f"{args.base_url.rstrip('/')}/v1/sandbox/tenants"
    req = urllib.request.Request(
        url,
        data=json.dumps({"name": args.name}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        payload = json.loads(resp.read().decode("utf-8"))

    print(json.dumps(payload, indent=2))
    print("\nAdd this to your .env file (never commit .env):")
    print(f"TMS_API_KEY={payload['api_key']}")


if __name__ == "__main__":
    main()
