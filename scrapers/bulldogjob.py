import json
import logging
import re
from typing import List, Optional
import httpx

from candidate_profile import CANDIDATE_PROFILE
from models import JobOffer, normalize_company, normalize_title
from scrapers.base import BaseScraper

logger = logging.getLogger(__name__)


class BulldogJobScraper(BaseScraper):
    """Scraper extracting job postings from BulldogJob Next.js initial props."""

    BASE_URL = "https://bulldogjob.pl"
    SEARCH_URL = "https://bulldogjob.pl/companies/jobs/s/experienceLevel,trainee,junior/language,python"

    @property
    def name(self) -> str:
        return "bulldogjob"

    def fetch_offers(self) -> List[JobOffer]:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko)",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Referer": "https://bulldogjob.pl/"
        }

        offers: List[JobOffer] = []
        try:
            with httpx.Client(headers=headers, timeout=15.0, follow_redirects=True) as client:
                resp = client.get(self.SEARCH_URL)
                if resp.status_code != 200:
                    logger.warning(f"[{self.name}] HTTP response status: {resp.status_code}")
                    return []

                idx = resp.text.find('__NEXT_DATA__')
                if idx == -1:
                    return []

                start = resp.text.find('>', idx) + 1
                end = resp.text.find('</script>', start)
                data = json.loads(resp.text[start:end])
                
                raw_jobs = data.get("props", {}).get("pageProps", {}).get("jobs", [])
                logger.info(f"[{self.name}] Ingested {len(raw_jobs)} raw postings.")

            grouped: dict[tuple[str, str], JobOffer] = {}
            for j in raw_jobs:
                offer = self._parse_job(j)
                if not offer or not self._is_location_valid(offer):
                    continue

                all_text = (offer.title + " " + " ".join(offer.requirements)).lower()
                if "python" not in all_text:
                    continue

                key = (normalize_company(offer.company), normalize_title(offer.title))
                if key not in grouped:
                    grouped[key] = offer
                else:
                    existing = grouped[key]
                    if offer.is_remote:
                        existing.is_remote = True
                    curr_locs = [c.strip() for c in existing.location.split(",") if c.strip()]
                    new_locs = [c.strip() for c in offer.location.split(",") if c.strip()]
                    for nl in new_locs:
                        if nl not in curr_locs:
                            curr_locs.append(nl)
                    existing.location = ", ".join(curr_locs[:3])

            offers = list(grouped.values())
            logger.info(f"[{self.name}] Filtered and deduplicated down to {len(offers)} matching offers. Fetching details...")

            with httpx.Client(headers=headers, timeout=10.0, follow_redirects=True) as client:
                for o in offers:
                    self._populate_offer_details(o, client)

        except Exception as e:
            logger.error(f"[{self.name}] Error during offer ingestion: {e}")

        return offers

    def _populate_offer_details(self, offer: JobOffer, client: httpx.Client) -> None:
        """Fetches individual offer page to extract full description from LD+JSON."""
        try:
            res = client.get(offer.url)
            if res.status_code != 200:
                return
            blocks = re.findall(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', res.text, re.S)
            for block in blocks:
                try:
                    data = json.loads(block)
                    if isinstance(data, dict) and data.get("description"):
                        clean_desc = re.sub(r"<[^>]+>", " ", data["description"])
                        offer.description = " ".join(clean_desc.split())
                        return
                except Exception:
                    continue
        except Exception as e:
            logger.debug(f"[{self.name}] Failed to fetch details for {offer.id}: {e}")

    def _is_location_valid(self, offer: JobOffer) -> bool:
        if offer.is_remote:
            return True
        loc_lower = offer.location.lower()
        allowed_cities = CANDIDATE_PROFILE["allowed_hybrid_onsite_cities"]
        return any(city in loc_lower for city in allowed_cities)

    def _parse_job(self, j: dict) -> Optional[JobOffer]:
        job_id = j.get("id")
        if not job_id:
            return None

        title = j.get("position") or "Brak tytułu"
        company = j.get("company", {}).get("name") or "Nieznana firma"
        full_url = f"{self.BASE_URL}/companies/jobs/{job_id}"

        exp = j.get("experienceLevel", "junior")
        seniority = [exp.capitalize()] if isinstance(exp, str) else ["Junior"]

        salary_str = None
        sal_data = j.get("denominatedSalaryLong")
        if sal_data and isinstance(sal_data, dict):
            money = sal_data.get("money")
            curr = sal_data.get("currency", "PLN")
            if money:
                salary_str = f"{money} {curr}"

        is_remote = bool(j.get("remote", False))
        city = j.get("city") or ("Zdalnie" if is_remote else "Polska")
        location = "Zdalnie" if is_remote else city
        requirements = j.get("technologyTags", [])

        return JobOffer(
            id=str(job_id),
            portal=self.name,
            title=title,
            company=company,
            url=full_url,
            seniority=seniority,
            salary=salary_str,
            location=location,
            is_remote=is_remote,
            requirements=requirements
        )
