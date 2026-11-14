"""
Shared constants, templates, and probability tables for the podcast corpus generator.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Topic keywords (used for classification, title/description generation,
# transcript transitions, and topic-specific enrichment)
# ---------------------------------------------------------------------------

TOPICS: dict[str, list[str]] = {
    "ml": [
        "neural networks", "transformers", "gradient descent", "dataset",
        "overfitting", "embeddings", "classifier", "loss function",
        "machine learning", "inference", "deep learning", "backpropagation",
        "reinforcement learning", "natural language processing", "computer vision",
        "generative models", "fine-tuning", "attention mechanism",
    ],
    "startups": [
        "venture capital", "funding round", "unit economics",
        "pivot", "product-market fit", "startup", "founder",
        "MVP", "runway", "traction", "seed stage", "series A",
        "growth hacking", "burn rate", "valuation", "pitch deck",
        "accelerator", "bootstrapping",
    ],
    "history": [
        "industrialization", "archival documents", "historiography",
        "primary sources", "chronology", "colonial period",
        "revolution", "census data", "ancient civilization",
        "medieval period", "world war", "cold war", "archaeology",
        "historical narrative", "empire", "migration",
    ],
    "science": [
        "quantum mechanics", "black holes", "evolution", "neurons",
        "hypothesis", "experiment", "observation", "theory of relativity",
        "particle physics", "genetics", "climate change", "cosmology",
        "biochemistry", "electromagnetism", "thermodynamics", "stem cells",
    ],
    "cinema": [
        "director", "editing", "screenplay", "cinematographer",
        "premiere", "film festival", "long take", "sound design",
        "box office", "indie film", "visual effects", "film score",
        "documentary", "casting", "color grading", "production design",
    ],
}

# Extended keyword lists for Wikipedia article classification
# (broader than TOPICS — catches more articles into each bucket)
TOPIC_CLASSIFICATION_KEYWORDS: dict[str, list[str]] = {
    "ml": [
        "artificial intelligence", "machine learning", "neural", "deep learning",
        "algorithm", "data science", "computer science", "programming",
        "software", "statistics", "probability", "computation",
        "robotics", "automation", "information technology", "database",
        "natural language", "image recognition", "classification",
    ],
    "startups": [
        "entrepreneur", "business", "company", "corporation", "economics",
        "investment", "finance", "market", "industry", "commerce",
        "management", "venture", "startup", "innovation", "trade",
        "banking", "stock", "profit", "revenue",
    ],
    "history": [
        "history", "war", "battle", "empire", "dynasty", "revolution",
        "ancient", "medieval", "century", "civilization", "kingdom",
        "colonial", "independence", "treaty", "archaeology", "historical",
        "monarch", "republic", "political",
    ],
    "science": [
        "physics", "biology", "chemistry", "astronomy", "medicine",
        "science", "scientific", "research", "theory", "experiment",
        "molecule", "atom", "cell", "organism", "planet", "star",
        "energy", "force", "species", "disease", "gene",
    ],
    "cinema": [
        "film", "movie", "cinema", "actor", "actress", "director",
        "television", "series", "animation", "studio", "award",
        "oscar", "screenwriter", "producer", "documentary", "theatre",
        "drama", "comedy", "horror",
    ],
}

# Filler words for generic template slots
FILLER: list[str] = [
    "today", "also", "conversation", "guest", "in detail", "question",
    "perspective", "example", "story", "approach", "experience", "team",
    "project", "decision", "idea", "practice", "takeaway", "context",
]

# ---------------------------------------------------------------------------
# Title templates
# ---------------------------------------------------------------------------

TITLE_TEMPLATES: list[str] = [
    "All About {kw}",
    "{kw}: A Deep Dive",
    "How {kw} Really Works",
    "{kw} and {kw2}: What You Need to Know",
    "{kw} Explained",
    "Talking {kw}",
    "The Truth About {kw}",
    "Understanding {kw}",
    "{kw} — Myths and Reality",
    "A Practical Guide to {kw}",
    "{kw}: Where to Start",
]

# ---------------------------------------------------------------------------
# Description templates (short show-notes style)
# ---------------------------------------------------------------------------

DESC_OPENINGS: list[str] = [
    "This episode is all about {kw}.",
    "The main topic today: {kw} and {kw2}.",
    "This episode focuses on the world of {kw}.",
    "In the spotlight — {kw} and everything around it.",
    "We tackle a big subject today: {kw}.",
]

DESC_BODY: list[str] = [
    "Key concepts covered: {kw}, {kw2}, {fill}.",
    "A dedicated segment on {kw} and why it matters.",
    "We discuss {kw}, {kw2}, and real-world examples.",
    "Second section — {kw}: breakdown, {fill}, and common misconceptions.",
    "We also touch on related topics: {kw2}, {fill}.",
    "Plenty of attention goes to {kw2} this time.",
    "The hands-on part — how {kw} plays out in practice.",
    "Episode segments: intro, {kw}, {kw2}, wrap-up.",
]

DESC_GUEST: list[str] = [
    "Our guest is {guest}, and we talk about {kw}.",
    "Joining the conversation — {guest}.",
    "In the studio — {guest}; the main theme: {kw}.",
]

DESC_CLOSINGS: list[str] = [
    "We wrap up with listener questions about {kw}.",
    "In the finale we revisit {kw} and summarize key points.",
    "Timestamps, links, and sources — in the description.",
    "Stay till the end: {fill} and our main conclusions.",
]

# ---------------------------------------------------------------------------
# Transcript templates (speaker-labeled dialogue)
# ---------------------------------------------------------------------------

TRANSCRIPT_INTROS: list[str] = [
    "Welcome everyone to {show}! Today we're diving into {kw}. I'm your host, {host}, and joining me is {guest}.",
    "Hey folks, welcome back to {show}. I'm {host}, and today we have a fantastic episode about {kw} with our guest {guest}.",
    "Hello and welcome to another episode of {show}. I'm {host}. Today's topic is {kw}, and I'm thrilled to have {guest} here.",
    "Welcome to {show}! I'm {host}. We've got a really exciting conversation ahead about {kw}. My guest today is {guest}.",
    "Hi everyone, {host} here with {show}. Today we're exploring {kw}. Please welcome {guest} to the show.",
    "Good to have you back on {show}. I'm {host}. Our topic today is {kw}, and we have {guest} joining us.",
    "This is {show} with {host}. Today's episode is a deep dive into {kw}. Very happy to be joined by {guest}.",
    "Hey there, welcome to {show}. I'm {host}, and today I'm sitting down with {guest} to talk all about {kw}.",
    "You're listening to {show}. I'm your host {host}. Today we tackle {kw} head-on with the help of {guest}.",
    "Welcome! This is {host} on {show}. We have a big topic today — {kw} — and an incredible guest, {guest}.",
    "Hello! You're tuned into {show} with me, {host}. Today's deep dive: {kw}. And our guest is none other than {guest}.",
    "Hi and welcome to {show}. I'm {host}. Buckle up — today we're going deep on {kw} with {guest}.",
    "What's up everyone, {host} here. Welcome to {show}. Our guest {guest} is here to help us unpack {kw}.",
    "Welcome to a brand new episode of {show}! I'm {host}. Today we'll be discussing {kw} with the brilliant {guest}.",
    "Hey! {host} here on {show}. Today we're getting into something really interesting — {kw}. My guest is {guest}.",
]

TRANSCRIPT_TRANSITIONS_GENERIC: list[str] = [
    "That's fascinating. Tell us more about that.",
    "Really interesting. Can you elaborate on that point?",
    "I think that's a great point. Let's dig deeper.",
    "Wow, I didn't know that. Go on.",
    "That makes a lot of sense. What else should people know?",
    "Interesting perspective. Let's continue with that thought.",
    "I love that. So what happens next?",
    "Right, that's key. Can you expand on that?",
    "Great insight. Let's keep going.",
    "That's a really important point. Keep going, please.",
    "Okay, so walk us through that in more detail.",
    "Super interesting. And then what?",
    "I see. That raises another question — please continue.",
    "Our listeners are probably wondering about that too. Tell us more.",
    "That's something I've always been curious about. Go ahead.",
    "Wonderful. What's the next piece of the puzzle?",
    "Right, so let's unpack that a bit more.",
    "Hold on, I want to make sure our audience catches that. Say more.",
    "Brilliant. So how does that connect to the bigger picture?",
    "I think that's crucial. Let's stay on that for a moment.",
]

TRANSCRIPT_TRANSITIONS_KEYWORD: list[str] = [
    "Speaking of {kw}, what are your thoughts on that?",
    "That actually ties into {kw}. Can you talk about that?",
    "Let's shift gears and talk about {kw}.",
    "I want to bring up {kw} — how does that fit in?",
    "This connects to something I've been meaning to ask about — {kw}.",
    "Now, {kw} is obviously a big part of this. What's your take?",
    "Before we move on, I want to touch on {kw}.",
    "And of course we can't ignore {kw}. Tell us about that.",
    "Let's pivot to {kw} for a moment. What do you think?",
    "You mentioned {kw} earlier — let's come back to that.",
]

TRANSCRIPT_OUTROS: list[str] = [
    "Thank you so much for being on the show, {guest}. This was an incredible conversation. Listeners, don't forget to subscribe to {show}!",
    "That's all the time we have for today. {guest}, thanks for joining us. And to our listeners — see you next week on {show}!",
    "{guest}, it's been an absolute pleasure. Thanks everyone for tuning in to {show}. Until next time!",
    "What a great episode. Thanks {guest} for sharing your expertise. Subscribe to {show} and leave us a review!",
    "And that's a wrap! Huge thanks to {guest}. If you enjoyed this, share {show} with a friend. See you next time!",
    "Thanks for listening to {show}. Big thanks to {guest} for a fantastic conversation. Links to everything in the description!",
    "We'll have to do this again, {guest}. Thanks everyone for listening to {show}. Hit subscribe and stay curious!",
    "That was {guest} on {show}. Thank you for tuning in, folks. Rate, review, and we'll catch you in the next episode!",
    "Alright, that's it for today's {show}. {guest}, thank you for your time. Listeners, the timestamps and links are below!",
    "What an episode! Thanks to {guest}, and thank you all for listening to {show}. Drop us a comment with your thoughts!",
]

# ---------------------------------------------------------------------------
# English names
# ---------------------------------------------------------------------------

FIRST_NAMES: list[str] = [
    "James", "Emma", "Michael", "Olivia", "David", "Sophia",
    "Daniel", "Isabella", "Matthew", "Ava", "Andrew", "Mia",
    "Thomas", "Charlotte", "William", "Amelia", "John", "Harper",
    "Robert", "Evelyn", "Ryan", "Abigail", "Kevin", "Emily",
    "Nathan", "Ella", "Brian", "Grace", "Patrick", "Chloe",
    "Marcus", "Lily", "Victor", "Zoe", "Samuel", "Nora",
    "Lucas", "Hannah", "Eric", "Aria", "Jason", "Scarlett",
    "Alex", "Luna", "Chris", "Layla", "Sean", "Riley",
]

LAST_NAMES: list[str] = [
    "Smith", "Johnson", "Williams", "Brown", "Jones",
    "Garcia", "Miller", "Davis", "Rodriguez", "Martinez",
    "Anderson", "Taylor", "Thomas", "Moore", "Jackson",
    "Martin", "Lee", "Thompson", "White", "Harris",
    "Clark", "Lewis", "Robinson", "Walker", "Young",
    "Allen", "King", "Wright", "Scott", "Green",
    "Baker", "Adams", "Nelson", "Hill", "Campbell",
    "Mitchell", "Roberts", "Carter", "Phillips", "Evans",
    "Turner", "Torres", "Parker", "Collins", "Edwards",
    "Stewart", "Morris", "Murphy", "Rivera", "Cook",
]

# ---------------------------------------------------------------------------
# Show name components
# ---------------------------------------------------------------------------

SHOW_NAME_PATTERNS: list[str] = [
    "The {adj} {noun} Podcast",
    "{noun} Talk",
    "The {noun} Hour",
    "{adj} {noun}",
    "Beyond {noun}",
    "{noun} Unplugged",
    "The {adj} Show",
    "{noun} Matters",
    "Inside {noun}",
    "{adj} Conversations",
]

SHOW_ADJECTIVES: list[str] = [
    "Deep", "Modern", "Weekly", "Daily", "Late Night",
    "Early Morning", "Curious", "Bold", "Open", "Raw",
    "Honest", "Creative", "Digital", "Future", "Big",
]

SHOW_NOUNS_BY_TOPIC: dict[str, list[str]] = {
    "ml": ["AI", "Code", "Data", "Algorithm", "Neural", "Tech", "Machine", "Byte"],
    "startups": ["Startup", "Hustle", "Venture", "Founder", "Growth", "Pitch", "Market"],
    "history": ["History", "Past", "Archive", "Chronicle", "Legacy", "Era", "Epoch"],
    "science": ["Science", "Lab", "Discovery", "Cosmos", "Research", "Frontier", "Theory"],
    "cinema": ["Cinema", "Screen", "Frame", "Reel", "Film", "Studio", "Cut"],
}

# ---------------------------------------------------------------------------
# Duration constants
# ---------------------------------------------------------------------------

MIN_DURATION_SEC = 300
MAX_DURATION_SEC = 10800
MEAN_DURATION_SEC = 3600
STD_DURATION_SEC = 1200

# ---------------------------------------------------------------------------
# Enrichment: format weights and probabilities
# ---------------------------------------------------------------------------

FORMAT_WEIGHTS: dict[str, float] = {
    "audio": 0.60,
    "video": 0.25,
    "live":  0.15,
}

# Probability of each optional field (base probability; may be adjusted by correlations)
FIELD_PROBABILITIES: dict[str, float] = {
    "chapters":         0.40,
    "sponsors":         0.30,
    "ratings":          0.50,
    "social_media":     0.35,
    "show_notes":       0.45,
    "explicit_content": 0.10,
    "location":         0.20,
    "transcript":       0.80,
}

# ---------------------------------------------------------------------------
# Enrichment: sponsor, platform, and social media pools
# ---------------------------------------------------------------------------

SPONSOR_POOL: list[dict[str, str]] = [
    {"name": "Squarespace",  "url": "https://squarespace.com"},
    {"name": "NordVPN",      "url": "https://nordvpn.com"},
    {"name": "Audible",      "url": "https://audible.com"},
    {"name": "Athletic Greens", "url": "https://athleticgreens.com"},
    {"name": "BetterHelp",   "url": "https://betterhelp.com"},
    {"name": "Shopify",      "url": "https://shopify.com"},
    {"name": "ExpressVPN",   "url": "https://expressvpn.com"},
    {"name": "Skillshare",   "url": "https://skillshare.com"},
    {"name": "HelloFresh",   "url": "https://hellofresh.com"},
    {"name": "Notion",       "url": "https://notion.so"},
    {"name": "Raycon",       "url": "https://raycon.com"},
    {"name": "MasterClass",  "url": "https://masterclass.com"},
    {"name": "SimpliSafe",   "url": "https://simplisafe.com"},
    {"name": "Monday.com",   "url": "https://monday.com"},
]

PROMO_CODE_PREFIXES: list[str] = [
    "PODCAST", "SHOW", "DEEP", "TALK", "LISTEN",
    "EPISODE", "SAVE", "HELLO", "START", "LEARN",
]

VIDEO_PLATFORMS: list[str] = ["YouTube", "Twitch", "Patreon", "Vimeo"]
VIDEO_RESOLUTIONS: list[str] = ["720p", "1080p", "4K"]

LIVE_PLATFORMS: list[str] = ["YouTube Live", "Twitter Spaces", "Clubhouse", "Twitch", "Discord Stage"]

SOCIAL_MEDIA_PLATFORMS: list[str] = [
    "twitter", "instagram", "reddit", "tiktok", "youtube",
    "linkedin", "facebook", "mastodon",
]

RATING_SOURCES: list[str] = [
    "Apple Podcasts", "Spotify", "Podchaser", "Goodpods",
]

# ---------------------------------------------------------------------------
# Enrichment: topic-specific field pools
# ---------------------------------------------------------------------------

SCIENCE_JOURNALS: list[str] = [
    "Nature", "Science", "PNAS", "Physical Review Letters",
    "The Lancet", "Cell", "New England Journal of Medicine",
    "Astrophysical Journal", "Chemical Reviews",
]

ML_GITHUB_ORGS: list[str] = [
    "huggingface", "pytorch", "tensorflow", "openai", "google-research",
    "facebookresearch", "microsoft", "deepmind", "anthropics", "langchain-ai",
]

ML_REPO_NAMES: list[str] = [
    "transformers", "llama", "stable-diffusion", "whisper",
    "langchain", "autogpt", "pytorch-lightning", "fastai",
    "scikit-learn", "sentence-transformers",
]

STARTUP_COMPANIES: list[str] = [
    "Stripe", "Notion", "Figma", "Vercel", "Linear",
    "Supabase", "Railway", "Render", "PlanetScale", "Retool",
    "Airtable", "Canva", "Miro", "Loom", "Calendly",
]

FUNDING_ROUNDS: list[str] = [
    "Pre-Seed", "Seed", "Series A", "Series B", "Series C", "Series D",
]

FILM_DIRECTORS: list[str] = [
    "Christopher Nolan", "Denis Villeneuve", "Greta Gerwig",
    "Martin Scorsese", "Quentin Tarantino", "Bong Joon-ho",
    "Wes Anderson", "Chloe Zhao", "Jordan Peele", "Ari Aster",
    "David Fincher", "Ridley Scott", "Sofia Coppola",
]

FILM_TITLES: list[str] = [
    "Oppenheimer", "Dune: Part Two", "Barbie", "Poor Things",
    "The Holdovers", "Killers of the Flower Moon", "Past Lives",
    "Anatomy of a Fall", "The Zone of Interest", "Saltburn",
    "American Fiction", "May December", "Priscilla", "Ferrari",
    "Napoleon", "Maestro", "The Iron Claw", "Dream Scenario",
]

HISTORICAL_ERAS: list[dict[str, str | int]] = [
    {"era": "Ancient Egypt",        "start_year": -3100, "end_year": -30},
    {"era": "Classical Greece",     "start_year": -510,  "end_year": -323},
    {"era": "Roman Empire",         "start_year": -27,   "end_year": 476},
    {"era": "Medieval Period",      "start_year": 500,   "end_year": 1500},
    {"era": "Renaissance",          "start_year": 1350,  "end_year": 1600},
    {"era": "Age of Exploration",   "start_year": 1400,  "end_year": 1600},
    {"era": "Enlightenment",        "start_year": 1685,  "end_year": 1815},
    {"era": "Industrial Revolution","start_year": 1760,  "end_year": 1840},
    {"era": "World War I",          "start_year": 1914,  "end_year": 1918},
    {"era": "Interwar Period",      "start_year": 1918,  "end_year": 1939},
    {"era": "World War II",         "start_year": 1939,  "end_year": 1945},
    {"era": "Cold War",             "start_year": 1947,  "end_year": 1991},
    {"era": "Space Race",           "start_year": 1957,  "end_year": 1975},
    {"era": "Digital Revolution",   "start_year": 1970,  "end_year": 2010},
]

# ---------------------------------------------------------------------------
# Chapter title templates (for the `chapters` enrichment field)
# ---------------------------------------------------------------------------

CHAPTER_TITLES_GENERIC: list[str] = [
    "Background and Context",
    "Key Concepts",
    "Deep Dive",
    "Practical Applications",
    "Common Misconceptions",
    "Listener Q&A",
    "Expert Insights",
    "Case Study",
    "Future Outlook",
    "Debate Segment",
    "Behind the Scenes",
    "Hot Takes",
    "Rapid Fire Questions",
    "The Big Picture",
    "Lessons Learned",
]

# ---------------------------------------------------------------------------
# Misc
# ---------------------------------------------------------------------------

PROGRESS_LOG_EVERY = 10_000
