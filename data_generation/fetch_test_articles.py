#!/usr/bin/env python3
"""
Fetch Wikipedia articles via REST API to build a topical text pool.

Uses category listing + search to collect ~100 articles per topic
without downloading the full Wikipedia dump.
"""

import json
import re
import time
import urllib.request
import urllib.parse

TARGET_PER_TOPIC = 100

# Seed articles — always fetched first (guaranteed relevant).
SEED_ARTICLES: dict[str, list[str]] = {
    "science": [
        "Black hole", "Quantum mechanics", "Theory of relativity",
        "Evolution", "DNA", "Thermodynamics", "Neuron", "Climate change",
        "Photosynthesis", "Cell (biology)", "Genetics", "Atom",
        "Plate tectonics", "Electromagnetism", "Periodic table",
    ],
    "ml": [
        "Machine learning", "Artificial neural network", "Deep learning",
        "Natural language processing", "Transformer (deep learning architecture)",
        "Backpropagation", "Reinforcement learning", "Computer vision",
        "Convolutional neural network", "Recurrent neural network",
        "Generative adversarial network", "Support-vector machine",
        "Random forest", "Gradient descent", "Overfitting",
    ],
    "history": [
        "World War I", "Industrial Revolution", "Roman Empire",
        "Cold War", "French Revolution", "Ancient Egypt",
        "Renaissance", "Space Race", "World War II",
        "Byzantine Empire", "Mongol Empire", "Ottoman Empire",
        "American Revolution", "Russian Revolution", "Ancient Greece",
    ],
    "startups": [
        "Venture capital", "Startup company", "Silicon Valley",
        "Initial public offering", "Entrepreneurship",
        "Business model", "Unicorn (finance)", "Y Combinator",
        "Angel investor", "Seed money", "Series A round",
        "Incubator (culture)", "Accelerator (culture)",
        "Private equity", "Crowdfunding",
    ],
    "cinema": [
        "Film director", "Cinematography", "Film editing",
        "Academy Awards", "Film noir", "Documentary film",
        "Animation", "Film score", "Screenwriting",
        "Film producer", "Film genre", "Independent film",
        "Visual effects", "Silent film", "Film criticism",
    ],
    "general": [
        "Podcast", "Internet", "Social media",
        "Artificial intelligence", "Globalization",
        "Streaming media", "World Wide Web", "Blogging",
        "Digital media", "Information technology",
    ],
}

# Wikipedia categories to crawl for each topic.
CATEGORIES: dict[str, list[str]] = {
    "science": [
        "Physics", "Chemistry", "Biology", "Astronomy",
        "Earth_sciences", "Neuroscience", "Ecology",
        "Molecular_biology", "Quantum_mechanics", "Thermodynamics",
    ],
    "ml": [
        "Machine_learning", "Artificial_intelligence",
        "Deep_learning", "Natural_language_processing",
        "Neural_network_architectures", "Statistical_classification",
        "Computational_statistics", "Data_mining",
    ],
    "history": [
        "Ancient_history", "Medieval_history", "Modern_history",
        "Military_history", "History_of_Europe",
        "History_of_science", "History_of_Asia",
        "Revolutions", "Empires",
    ],
    "startups": [
        "Venture_capital", "Entrepreneurship",
        "Business_incubators", "Financial_technology",
        "Electronic_commerce", "Sharing_economy",
        "Dot-com_bubble", "Private_equity",
    ],
    "cinema": [
        "Film_genres", "Filmmaking", "Film_theory",
        "Film_awards", "History_of_film",
        "Cinematic_techniques", "Animation_techniques",
        "Film_production", "Screenwriting",
    ],
    "general": [
        "Podcasting", "Mass_media", "Digital_media",
        "Internet_culture", "New_media",
    ],
}

# Fallback search queries if categories don't yield enough.
SEARCH_QUERIES: dict[str, list[str]] = {
    "science": [
        "physics theory", "chemistry element", "biology organism",
        "astronomy discovery", "scientific experiment", "Nobel Prize physics",
        "genetics research", "neuroscience brain",
    ],
    "ml": [
        "machine learning algorithm", "neural network architecture",
        "deep learning model", "NLP transformer", "computer vision method",
        "AI benchmark dataset", "language model",
    ],
    "history": [
        "ancient civilization", "medieval kingdom", "world war battle",
        "colonial empire", "historical revolution", "archaeological discovery",
        "dynasty history", "peace treaty",
    ],
    "startups": [
        "startup technology company", "venture capital firm",
        "silicon valley company", "tech IPO", "fintech company",
        "business incubator program", "startup acquisition",
    ],
    "cinema": [
        "film movement", "movie director award", "cinema technique",
        "animated film studio", "film festival international",
        "screenwriter famous", "documentary award",
    ],
    "general": [
        "podcast popular", "internet technology", "social media platform",
        "streaming service", "digital communication",
    ],
}


def _api_call(params: dict[str, str]) -> dict | None:
    """Make a Wikipedia API call and return parsed JSON."""
    qs = urllib.parse.urlencode(params)
    url = f"https://en.wikipedia.org/w/api.php?{qs}"
    req = urllib.request.Request(url, headers={"User-Agent": "BDISCoursework/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode())
    except Exception as e:
        print(f"  API error: {e}")
        return None


def fetch_article(title: str) -> str | None:
    """Fetch plain text extract of a Wikipedia article."""
    data = _api_call({
        "action": "query",
        "titles": title,
        "prop": "extracts",
        "explaintext": "1",
        "format": "json",
    })
    if not data:
        return None
    pages = data["query"]["pages"]
    for page in pages.values():
        if "missing" in page:
            return None
        return page.get("extract", "")
    return None


def fetch_category_members(category: str, limit: int = 50) -> list[str]:
    """Fetch article titles from a Wikipedia category."""
    titles: list[str] = []
    cmcontinue = None

    while len(titles) < limit:
        params = {
            "action": "query",
            "list": "categorymembers",
            "cmtitle": f"Category:{category}",
            "cmtype": "page",
            "cmlimit": str(min(50, limit - len(titles))),
            "format": "json",
        }
        if cmcontinue:
            params["cmcontinue"] = cmcontinue

        data = _api_call(params)
        if not data:
            break

        members = data.get("query", {}).get("categorymembers", [])
        if not members:
            break

        for m in members:
            titles.append(m["title"])

        cont = data.get("continue", {})
        cmcontinue = cont.get("cmcontinue")
        if not cmcontinue:
            break
        time.sleep(0.5)

    return titles


def search_articles(query: str, limit: int = 20) -> list[str]:
    """Search Wikipedia and return article titles."""
    data = _api_call({
        "action": "query",
        "list": "search",
        "srsearch": query,
        "srlimit": str(limit),
        "srnamespace": "0",
        "format": "json",
    })
    if not data:
        return []
    results = data.get("query", {}).get("search", [])
    return [r["title"] for r in results]


def discover_titles(topic: str, target: int) -> list[str]:
    """Collect unique article titles for a topic from seeds, categories, and search."""
    seen: set[str] = set()
    titles: list[str] = []

    def _add(t: str) -> None:
        if t not in seen:
            seen.add(t)
            titles.append(t)

    # 1) Seed articles
    for t in SEED_ARTICLES.get(topic, []):
        _add(t)

    # 2) Category members
    if len(titles) < target:
        for cat in CATEGORIES.get(topic, []):
            if len(titles) >= target:
                break
            print(f"  Browsing Category:{cat}...")
            time.sleep(1.0)
            need = target - len(titles)
            members = fetch_category_members(cat, limit=min(50, need))
            for t in members:
                _add(t)

    # 3) Search fallback
    if len(titles) < target:
        for query in SEARCH_QUERIES.get(topic, []):
            if len(titles) >= target:
                break
            print(f"  Searching: '{query}'...")
            time.sleep(1.0)
            results = search_articles(query, limit=20)
            for t in results:
                _add(t)

    return titles[:target]


def clean_text(text: str) -> str:
    """Remove section headings and other artifacts from Wikipedia plaintext."""
    text = re.sub(r"^=+\s*(.*?)\s*=+$", r"\1", text, flags=re.M)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def chunk_text(text: str, min_words: int = 300, max_words: int = 800) -> list[str]:
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    chunks, current, wc = [], [], 0
    for para in paragraphs:
        pw = len(para.split())
        if pw < 20:
            continue
        current.append(para)
        wc += pw
        if wc >= min_words:
            if wc > max_words and len(current) > 1:
                overflow = current.pop()
                chunks.append("\n\n".join(current))
                current, wc = [overflow], len(overflow.split())
            else:
                chunks.append("\n\n".join(current))
                current, wc = [], 0
    if current and wc >= min_words:
        chunks.append("\n\n".join(current))
    return chunks


def main():
    out_path = "text_pool_test.jsonl"
    total = 0
    skipped = 0

    with open(out_path, "w", encoding="utf-8") as f:
        for topic in SEED_ARTICLES:
            print(f"\n{'='*50}")
            print(f"Topic: {topic} (target: {TARGET_PER_TOPIC} articles)")
            print(f"{'='*50}")

            titles = discover_titles(topic, TARGET_PER_TOPIC)
            print(f"  Discovered {len(titles)} titles")

            fetched = 0
            for title in titles:
                print(f"  [{fetched+1}/{len(titles)}] {title}")
                time.sleep(1.0)
                text = fetch_article(title)
                if not text or len(text.split()) < 300:
                    print(f"    Skipped (too short or empty)")
                    skipped += 1
                    continue
                text = clean_text(text)
                chunks = chunk_text(text)
                for chunk in chunks:
                    record = {
                        "topic": topic,
                        "text": chunk,
                        "word_count": len(chunk.split()),
                        "source_title": title,
                    }
                    f.write(json.dumps(record, ensure_ascii=False) + "\n")
                    total += 1
                fetched += 1
                print(f"    → {len(chunks)} chunks (total: {total})")

            print(f"  Topic '{topic}': {fetched} articles fetched, {skipped} skipped")

    print(f"\nDone: {total} chunks → {out_path}")


if __name__ == "__main__":
    main()
