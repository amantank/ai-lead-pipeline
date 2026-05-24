import asyncio, httpx, re
from monitors.hacker_news_monitor import HackerNewsMonitor
from monitors.base_monitor import Lead

async def main():
    kw = "need a developer"
    m = HackerNewsMonitor([kw])
    url = f"https://hn.algolia.com/api/v1/search_by_date?query={kw}&tags=story"
    data = httpx.get(url).json()
    print("Found", len(data.get("hits", [])))
    
    for hit in data.get("hits", []):
        lead = await m.extract_lead(hit)
        if lead:
            if m.matches_keywords(lead.content):
                print("MATCH:", lead.title if hasattr(lead, 'title') else lead.metadata.get('title'))
            else:
                print("NO MATCH:", lead.metadata.get('title'))
                print("   content:", lead.content[:50])

asyncio.run(main())
