#!/usr/bin/env python3
"""Fetch a handful of Wikipedia articles via REST API to build a small test text pool."""

import json
import time
import urllib.request
import urllib.parse

ARTICLES = {
    "science": [
        "Black hole", "Quantum mechanics", "Theory of relativity",
        "Evolution", "DNA", "Thermodynamics", "Neuron", "Climate change",
    ],
    "ml": [
        "Machine learning", "Artificial neural network", "Deep learning",
        "Natural language processing", "Transformer (deep learning architecture)",
        "Backpropagation", "Reinforcement learning", "Computer vision",
    ],
    "history": [
        "World War I", "Industrial Revolution", "Roman Empire",
        "Cold War", "French Revolution", "Ancient Egypt",
        "Renaissance", "Space Race",
    ],
    "startups": [
        "Venture capital", "Startup company", "Silicon Valley",
        "Initial public offering", "Entrepreneurship",
        "Business model", "Unicorn (finance)", "Y Combinator",
    ],
    "cinema": [
        "Film director", "Cinematography", "Film editing",
        "Academy Awards", "Film noir", "Documentary film",
        "Animation", "Film score",
    ],
    "general": [
        "Podcast", "Internet", "Social media",
        "Artificial intelligence", "Globalization",
    ],
}


def fetch_article(title: str) -> str | None:
    """Fetch plain text extract of a Wikipedia article."""
    params = urllib.parse.urlencode({
        "action": "query",
        "titles": title,
        "prop": "extracts",
        "explaintext": "1",
        "format": "json",
    })
    url = f"https://en.wikipedia.org/w/api.php?{params}"
    req = urllib.request.Request(url, headers={"User-Agent": "BDISCoursework/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode())
            pages = data["query"]["pages"]
            for page in pages.values():
                return page.get("extract", "")
    except Exception as e:
        print(f"  Failed to fetch '{title}': {e}")
        return None


def clean_text(text: str) -> str:
    """Remove section headings and other artifacts from Wikipedia plaintext."""
    import re
    # Remove lines like "=== Heading ===" or "== Heading =="
    text = re.sub(r"^=+\s*(.*?)\s*=+$", r"\1", text, flags=re.M)
    # Remove empty lines left over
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
    with open(out_path, "w", encoding="utf-8") as f:
        for topic, titles in ARTICLES.items():
            for title in titles:
                print(f"Fetching: {title} ({topic})")
                time.sleep(1.5)  # avoid 429 rate limiting
                text = fetch_article(title)
                if not text or len(text.split()) < 300:
                    print(f"  Skipped (too short or empty)")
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
                print(f"  → {len(chunks)} chunks")
    print(f"\nDone: {total} chunks → {out_path}")


if __name__ == "__main__":
    main()
