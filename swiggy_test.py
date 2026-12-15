import argparse
import csv
import json
import os
import re
import sys
import urllib.parse
from urllib.parse import urljoin

from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from playwright.async_api import async_playwright
from playwright.sync_api import sync_playwright


SWIGGY_SEARCH = "https://www.swiggy.com/search"

OUTPUT_FIELDS = [
    "city",
    "location",
    "restaurant",
    "restaurant_rating",
    "restaurant_ratings_count",
    "delivery_time",
    "dish",
    "price",
    "dish_category",
    "dish_rating",
    "dish_ratings_count",
    "open",
    "swiggy_url",
]


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Find restaurants in a city that list a specific food item.",
        epilog=(
            'Example: python swiggy_test.py "dabeli" --city Ahmedabad\n'
            "Use a locality in --city for a more precise delivery area."
        ),
    )
    parser.add_argument("item", nargs="?", default="dabeli", help="food or dish to find")
    parser.add_argument(
        "legacy_pattern",
        nargs="?",
        help=argparse.SUPPRESS,
    )
    parser.add_argument("--city", default="Bhuj", help="city to search (default: Bhuj)")
    parser.add_argument(
        "--match-regex",
        help="optional regex for matching dish names instead of a normalized phrase match",
    )
    parser.add_argument(
        "--max-restaurants",
        type=int,
        default=50,
        help="maximum Swiggy search result groups to process (default: 50)",
    )
    args = parser.parse_args(argv)
    if not args.city.strip():
        parser.error("--city cannot be empty")
    if args.max_restaurants < 1:
        parser.error("--max-restaurants must be at least 1")
    if args.match_regex and args.legacy_pattern:
        parser.error("Use either --match-regex or the legacy positional regex, not both")
    return args


def search_page_url(query):
    return f"{SWIGGY_SEARCH}?{urllib.parse.urlencode({'query': query})}"


def normalize_name(value):
    return re.sub(r"[\W_]+", "", value.casefold())


def matching_pattern(item, custom_pattern=None):
    if not custom_pattern:
        return None
    try:
        return re.compile(custom_pattern, re.IGNORECASE)
    except re.error as error:
        raise ValueError(f"Invalid dish matching regex: {error}") from error


def item_matches(name, item, pattern):
    if pattern:
        return bool(pattern.search(name))
    query_words = re.findall(r"[^\W_]+", item.casefold())
    name_words = re.findall(r"[^\W_]+", name.casefold())
    return bool(query_words) and any(
        name_words[index : index + len(query_words)] == query_words
        for index in range(len(name_words) - len(query_words) + 1)
    )


def city_slug(city):
    return re.sub(r"[^a-z0-9]+", "-", city.casefold()).strip("-") or "city"


def select_city(page, city):
    page.locator("header [role='button']").first.click(timeout=10000)
    location_input = page.get_by_placeholder("Search for area, street name..")
    location_input.wait_for(state="visible", timeout=10000)
    location_input.fill(city)
    page.wait_for_timeout(1200)

    suggestions = page.evaluate(
        """() => Array.from(document.querySelectorAll('div'))
            .filter(el => el.children.length === 2 &&
                Array.from(el.children).every(child =>
                    child.tagName === 'DIV' && child.children.length === 0))
            .map(el => ({
                name: el.children[0].innerText.trim(),
                address: el.children[1].innerText.trim()
            }))
            .filter(item => item.name && item.address)"""
    )
    city_name = city.split(",")[0].strip()
    city_pattern = re.compile(rf"(?<!\w){re.escape(city_name)}(?!\w)", re.IGNORECASE)
    matches = []
    for suggestion in suggestions:
        name, address = suggestion["name"], suggestion["address"]
        name_matches = bool(city_pattern.search(name))
        address_matches = bool(city_pattern.search(address))
        if not name_matches and not address_matches:
            continue
        score = 3 if normalize_name(name) == normalize_name(city_name) else 2 if (
            name_matches and address_matches
        ) else 1
        matches.append((score, suggestion))

    if not matches:
        raise RuntimeError(
            f"Swiggy returned no location suggestion matching '{city}'. "
            "Try a locality or a more specific city name."
        )

    matches.sort(key=lambda result: result[0], reverse=True)
    selected = matches[0][1]
    page.get_by_text(selected["name"], exact=True).last.click(timeout=10000)
    page.wait_for_timeout(1500)
    selected_location = " ".join(
        page.locator("header [role='button']").first.inner_text().split()
    )
    if not city_pattern.search(selected_location):
        raise RuntimeError(
            f"Swiggy did not confirm the requested location '{city}'. "
            f"Selected location: {selected_location or 'unknown'}"
        )
    return selected_location


def parse_restaurant_summary(text):
    flat_text = " ".join(text.split())
    flat_match = re.search(
        r"((?:(\d+(?:\.\d+)?)\s*\(([\d,.]+[Kk+]*)\)|--)\s*[^A-Za-z0-9]*\s*"
        r"(\d+\s*-\s*\d+\s*MINS|\d+\s*MINS|--))",
        flat_text,
        re.IGNORECASE,
    )
    if flat_match:
        restaurant = re.sub(r"^Ad", "", flat_text[: flat_match.start()], flags=re.I).strip()
        return (
            restaurant,
            flat_match.group(2) or "",
            flat_match.group(3) or "",
            flat_match.group(4) or "",
        )

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    lines = [line for line in lines if line.casefold() != "ad"]
    if not lines:
        return "", "", "", ""
    restaurant = lines[0]
    summary = " ".join(lines[1:])
    rating_match = re.search(r"(\d+(?:\.\d+)?)\s*\(([\d,.]+[Kk+]*)\)", summary)
    delivery_match = re.search(
        r"(\d+\s*-\s*\d+\s*MINS|\d+\s*MINS|--)",
        summary,
        re.IGNORECASE,
    )
    return (
        restaurant,
        rating_match.group(1) if rating_match else "",
        rating_match.group(2) if rating_match else "",
        delivery_match.group(1) if delivery_match else "",
    )


def collect_search_results(page, city, location, item, pattern, max_restaurants):
    groups = page.locator('[data-testid="search-pl-dish-group-card"]').evaluate_all(
        """(cards, limit) => cards.slice(0, limit).map(card => {
            const link = card.querySelector('a[href*="-rest"]');
            const text = el => el ? el.textContent.trim() : '';
            return {
                restaurant_text: text(link),
                restaurant_url: link ? link.getAttribute('href') : '',
                group_text: text(card),
                dishes: Array.from(card.querySelectorAll(
                    '[data-testid="normal-dish-item"]'
                )).map(dish => ({
                    description: text(dish.querySelector('p')),
                    labels: Array.from(dish.querySelectorAll('[aria-hidden="true"]'))
                        .map(label => label.textContent.trim())
                }))
            };
        })""",
        max_restaurants,
    )
    return parse_search_groups(groups, city, location, item, pattern)


def parse_search_groups(groups, city, location, item, pattern):
    hits = []

    for group in groups:
        if not group["restaurant_url"] or not group["restaurant_text"]:
            continue

        restaurant, rating, ratings_count, delivery_time = parse_restaurant_summary(
            group["restaurant_text"]
        )
        restaurant_url = urljoin("https://www.swiggy.com", group["restaurant_url"])
        open_status = (
            "Closed" if re.search(r"\bOpens on\b", group["group_text"], re.I) else ""
        )

        for dish in group["dishes"]:
            description = dish["description"]
            labels = [label.strip() for label in dish["labels"] if label.strip()]
            dish_names = [
                label
                for label in labels
                if item_matches(label, item, pattern)
                and not re.fullmatch(r"[-+−\s]*AddAdd\d*[-+−\s]*", label, re.I)
            ]
            if not dish_names:
                continue

            dish_name = dish_names[0]
            price_match = re.search(
                r"Costs:\s*([\d,]+(?:\.\d+)?)\s*rupees",
                description,
                re.IGNORECASE,
            )
            price = (
                float(price_match.group(1).replace(",", ""))
                if price_match
                else ""
            )
            category_match = re.match(
                r"^\s*(Veg|Non[- ]?Veg)\s+Item",
                description,
                re.IGNORECASE,
            )
            dish_rating = ""
            dish_ratings_count = ""
            try:
                name_index = labels.index(dish_name)
                if name_index + 2 < len(labels):
                    if re.fullmatch(r"\d+(?:\.\d+)?", labels[name_index + 1]) and re.fullmatch(
                        r"\([\d,.]+[Kk+]*\)", labels[name_index + 2]
                    ):
                        dish_rating = labels[name_index + 1]
                        dish_ratings_count = labels[name_index + 2].strip("()")
            except ValueError:
                pass

            hits.append(
                {
                    "city": city,
                    "location": location,
                    "restaurant": restaurant,
                    "restaurant_rating": rating,
                    "restaurant_ratings_count": ratings_count,
                    "delivery_time": delivery_time,
                    "dish": dish_name,
                    "price": price,
                    "dish_category": category_match.group(1) if category_match else "",
                    "dish_rating": dish_rating,
                    "dish_ratings_count": dish_ratings_count,
                    "open": open_status,
                    "swiggy_url": restaurant_url,
                }
            )
    return hits


def wait_for_search_results(page):
    page.wait_for_function(
        """() => {
            const card = document.querySelector('[data-testid="search-pl-dish-group-card"]');
            const noResults = /no results|no dishes|no restaurants/i.test(document.body.innerText);
            if (!card) return noResults;
            const link = card.querySelector('a[href*="-rest"]');
            const dish = card.querySelector('[data-testid="normal-dish-item"]');
            return noResults || Boolean(link && link.innerText.trim() &&
                dish && dish.innerText.trim());
        }""",
        timeout=30000,
    )


def item_slug(item):
    return re.sub(r"[^a-z0-9]+", "-", item.casefold()).strip("-") or "item"


def browser_endpoint():
    endpoint = os.getenv("BROWSERLESS_WS_ENDPOINT", "").strip()
    if endpoint:
        return endpoint
    token = os.getenv("BROWSERLESS_TOKEN", "").strip()
    if token:
        return (
            "wss://production-sfo.browserless.io"
            f"?token={urllib.parse.quote(token, safe='')}"
        )
    return None


def search_swiggy(item, city, max_restaurants=50, match_regex=None):
    item = item.strip()
    city = city.strip()
    if not item:
        raise ValueError("Food item cannot be blank")
    if not city:
        raise ValueError("City cannot be blank")
    if not 1 <= max_restaurants <= 50:
        raise ValueError("max_restaurants must be between 1 and 50")

    pattern = matching_pattern(item, match_regex)
    endpoint = browser_endpoint()
    if not endpoint and os.getenv("VERCEL"):
        raise RuntimeError(
            "Configure BROWSERLESS_WS_ENDPOINT in the server environment."
        )

    with sync_playwright() as playwright:
        if endpoint:
            browser = playwright.chromium.connect_over_cdp(endpoint, timeout=60000)
            page = browser.new_page(
                locale="en-IN",
                viewport={"width": 1365, "height": 900},
            )
        else:
            headless = os.getenv("PLAYWRIGHT_HEADLESS", "true").strip().lower() not in {
                "0",
                "false",
                "no",
            }
            launch_options = {"headless": headless}
            channel = os.getenv(
                "PLAYWRIGHT_CHANNEL",
                "chrome" if sys.platform == "win32" else "",
            )
            if channel and channel.lower() != "chromium":
                launch_options["channel"] = channel
            browser = playwright.chromium.launch(**launch_options)
            context = browser.new_context(
                locale="en-IN",
                viewport={"width": 1365, "height": 900},
            )
            page = context.new_page()
        try:
            page.goto(
                search_page_url(item),
                wait_until="domcontentloaded",
                timeout=60000,
            )
            location = select_city(page, city)
            page.goto(
                search_page_url(item),
                wait_until="domcontentloaded",
                timeout=60000,
            )

            dishes_tab = page.get_by_test_id("search-tab-Dishes")
            if dishes_tab.get_attribute("aria-selected") != "true":
                dishes_tab.click(timeout=10000)
            wait_for_search_results(page)

            hits = collect_search_results(
                page,
                city,
                location,
                item,
                pattern,
                max_restaurants,
            )
        finally:
            browser.close()

    return {
        "success": True,
        "source": "Swiggy",
        "city": city,
        "item": item,
        "location": location,
        "max_restaurants": max_restaurants,
        "total_restaurants": len({hit["swiggy_url"] for hit in hits}),
        "total_dishes": len(hits),
        "data": hits,
    }


async def select_city_async(page, city):
    await page.locator("header [role='button']").first.click(timeout=10000)
    location_input = page.get_by_placeholder("Search for area, street name..")
    await location_input.wait_for(state="visible", timeout=10000)
    await location_input.fill(city)
    city_parts = [part.strip() for part in city.split(",") if part.strip()]
    city_name = city_parts[0]
    locality_terms = city_parts[1:]
    await page.wait_for_function(
        """city => Array.from(document.querySelectorAll('div')).some(el =>
            el.children.length === 2 &&
            Array.from(el.children).every(child =>
                child.tagName === 'DIV' && child.children.length === 0) &&
            (el.children[0].innerText.toLowerCase().includes(city.toLowerCase()) ||
             el.children[1].innerText.toLowerCase().includes(city.toLowerCase())))""",
        arg=city_name,
        timeout=10000,
    )

    suggestions = await page.evaluate(
        """() => Array.from(document.querySelectorAll('div'))
            .filter(el => el.children.length === 2 &&
                Array.from(el.children).every(child =>
                    child.tagName === 'DIV' && child.children.length === 0))
            .map(el => ({
                name: el.children[0].innerText.trim(),
                address: el.children[1].innerText.trim()
            }))
            .filter(item => item.name && item.address)"""
    )
    city_pattern = re.compile(rf"(?<!\w){re.escape(city_name)}(?!\w)", re.IGNORECASE)
    locality_patterns = [
        re.compile(rf"(?<!\w){re.escape(term)}(?!\w)", re.IGNORECASE)
        for term in locality_terms
    ]
    matches = []
    for suggestion in suggestions:
        name, address = suggestion["name"], suggestion["address"]
        name_matches = bool(city_pattern.search(name))
        address_matches = bool(city_pattern.search(address))
        if not name_matches and not address_matches:
            continue
        combined_location = f"{name} {address}"
        if any(not pattern.search(combined_location) for pattern in locality_patterns):
            continue
        score = 3 if normalize_name(name) == normalize_name(city_name) else 2 if (
            name_matches and address_matches
        ) else 1
        matches.append((score, suggestion))

    if not matches:
        raise RuntimeError(
            f"Swiggy returned no location suggestion matching '{city}'. "
            "Try a nearby locality that Swiggy lists."
        )

    matches.sort(key=lambda result: result[0], reverse=True)
    selected = matches[0][1]
    await page.get_by_text(selected["name"], exact=True).last.click(timeout=10000)
    try:
        await page.wait_for_function(
            """city => {
                const button = document.querySelector("header [role='button']");
                return Boolean(button &&
                    button.innerText.toLowerCase().includes(city.toLowerCase()));
            }""",
            arg=city_name,
            timeout=10000,
        )
    except PlaywrightTimeoutError:
        pass
    selected_location = " ".join(
        (await page.locator("header [role='button']").first.inner_text()).split()
    )
    if not city_pattern.search(selected_location) or any(
        not pattern.search(selected_location) for pattern in locality_patterns
    ):
        raise RuntimeError(
            f"Swiggy did not confirm the requested location '{city}'. "
            f"Selected location: {selected_location or 'unknown'}"
        )
    return selected_location


async def wait_for_search_results_async(page):
    await page.wait_for_function(
        """() => {
            const card = document.querySelector('[data-testid="search-pl-dish-group-card"]');
            const noResults = /no results|no dishes|no restaurants/i.test(document.body.innerText);
            if (!card) return noResults;
            const link = card.querySelector('a[href*="-rest"]');
            const dish = card.querySelector('[data-testid="normal-dish-item"]');
            return noResults || Boolean(link && link.textContent.trim() &&
                dish && dish.textContent.trim());
        }""",
        timeout=30000,
    )


async def collect_search_results_async(page, city, location, item, pattern, max_restaurants):
    groups = await page.locator(
        '[data-testid="search-pl-dish-group-card"]'
    ).evaluate_all(
        """(cards, limit) => cards.slice(0, limit).map(card => {
            const link = card.querySelector('a[href*="-rest"]');
            const text = el => el ? el.textContent.trim() : '';
            return {
                restaurant_text: text(link),
                restaurant_url: link ? link.getAttribute('href') : '',
                group_text: text(card),
                dishes: Array.from(card.querySelectorAll(
                    '[data-testid="normal-dish-item"]'
                )).map(dish => ({
                    description: text(dish.querySelector('p')),
                    labels: Array.from(dish.querySelectorAll('[aria-hidden="true"]'))
                        .map(label => label.textContent.trim())
                }))
            };
        })""",
        max_restaurants,
    )
    return parse_search_groups(groups, city, location, item, pattern)


async def search_swiggy_async(item, city, max_restaurants=50, match_regex=None):
    item = item.strip()
    city = city.strip()
    if not item:
        raise ValueError("Food item cannot be blank")
    if not city:
        raise ValueError("City cannot be blank")
    if not 1 <= max_restaurants <= 50:
        raise ValueError("max_restaurants must be between 1 and 50")

    pattern = matching_pattern(item, match_regex)
    endpoint = browser_endpoint()
    if not endpoint and os.getenv("VERCEL"):
        raise RuntimeError(
            "Configure BROWSERLESS_WS_ENDPOINT in the server environment."
        )

    stage = "start Playwright driver"
    try:
        async with async_playwright() as playwright:
            if endpoint:
                stage = "connect to Browserless"
                browser = await playwright.chromium.connect_over_cdp(
                    endpoint,
                    timeout=60000,
                )
                stage = "create Browserless page"
                page = await browser.new_page(
                    locale="en-IN",
                    viewport={"width": 1365, "height": 900},
                )
            else:
                headless = os.getenv("PLAYWRIGHT_HEADLESS", "true").strip().lower() not in {
                    "0",
                    "false",
                    "no",
                }
                launch_options = {"headless": headless}
                channel = os.getenv(
                    "PLAYWRIGHT_CHANNEL",
                    "chrome" if sys.platform == "win32" else "",
                )
                if channel and channel.lower() != "chromium":
                    launch_options["channel"] = channel
                browser = await playwright.chromium.launch(**launch_options)
                context = await browser.new_context(
                    locale="en-IN",
                    viewport={"width": 1365, "height": 900},
                )
                page = await context.new_page()
            try:
                stage = "open Swiggy search page"
                await page.goto(
                    search_page_url(item),
                    wait_until="domcontentloaded",
                    timeout=60000,
                )
                stage = "select Swiggy city"
                location = await select_city_async(page, city)
                stage = "reload Swiggy search page"
                await page.goto(
                    search_page_url(item),
                    wait_until="domcontentloaded",
                    timeout=60000,
                )

                stage = "select Dishes tab"
                dishes_tab = page.get_by_test_id("search-tab-Dishes")
                if await dishes_tab.get_attribute("aria-selected") != "true":
                    await dishes_tab.click(timeout=10000)
                stage = "wait for Swiggy dish results"
                await wait_for_search_results_async(page)

                stage = "extract Swiggy dish results"
                hits = await collect_search_results_async(
                    page,
                    city,
                    location,
                    item,
                    pattern,
                    max_restaurants,
                )
            finally:
                stage = "close Browserless browser"
                await browser.close()
    except ValueError:
        raise
    except Exception as exc:
        raise RuntimeError(
            f"Browser automation failed during {stage}: "
            f"{type(exc).__name__}: {exc}"
        ) from exc

    return {
        "success": True,
        "source": "Swiggy",
        "city": city,
        "item": item,
        "location": location,
        "max_restaurants": max_restaurants,
        "total_restaurants": len({hit["swiggy_url"] for hit in hits}),
        "total_dishes": len(hits),
        "data": hits,
    }


def main(argv=None):
    args = parse_args(argv)
    result = search_swiggy(
        args.item,
        args.city,
        max_restaurants=args.max_restaurants,
        match_regex=args.match_regex or args.legacy_pattern,
    )
    hits = result["data"]
    names = sorted({hit["restaurant"] for hit in hits})
    print(f"\n=== {args.item}: {len(names)} matching restaurants in {args.city} ===")
    for name in names:
        print(f" - {name}")

    output_base = f"swiggy_{city_slug(args.city)}_{item_slug(args.item)}_suppliers"
    with open(f"{output_base}.csv", "w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=OUTPUT_FIELDS)
        writer.writeheader()
        writer.writerows(hits)
    with open(f"{output_base}.json", "w", encoding="utf-8") as file:
        json.dump(hits, file, ensure_ascii=False, indent=2)
    print(f"\nSaved {output_base}.csv and {output_base}.json")


if __name__ == "__main__":
    main()
