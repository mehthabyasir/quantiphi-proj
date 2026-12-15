#Problem Statement: News Aggregator
The Mission: Develop a personalized news aggregation platform that consolidates content
from various APIs into a clean, distraction-free reading feed with smart bookmarking.
Frontend UI & User Interaction:
● Infinite Scroll Feed: A main viewport that fetches articles as the user scrolls, featuring
cards with thumbnails, headlines, source tags, and timestamps.
● Category Tabs: A sticky horizontal navigation bar to filter articles by topics like 'Tech',
'Finance', 'Global', and 'Sports'.
● Reading Mode: Clicking a card opens a modal view containing the article body, with
an "Add to History" or "Bookmark" button.
Backend Logic & State Management:
● Content Aggregation Pipeline: Fetches data from NewsAPI or GNews API, normalizing
disparate schemas into a single unified article card model for the frontend.
● History/Bookmark Persistence: Uses MongoDB to store user-specific JSON objects
representing reading history and saved article references to ensure persistent access

based on my chatbot understanding, additionally implement two more features
