# TikTok and Threads data summary (Hanoi LEZ crawl)

Data as of 30/12/2026, from the files in `data/tiktok/` and `data/threads/`.

## Summary

- **4,884 comments saved:** 2,027 from TikTok (42 videos) and 2,857 from Threads (207 posts).
- **Pilot 1 has no data** on either platform.
- **Coverage is very uneven.** Threads pilot 2 alone holds 2,763 comments, 57% of the total. Threads pilots 3 and 4 hold 44 and 50.
- **Reply collection is incomplete** on both platforms (see "Data quality").
- **The data still needs a relevance check** before analysis. Posts were screened by hand, but individual comments were not.

## Pilot weeks

| Pilot | Week | Focus |
|---|---|---|
| 1 | 12/12–18/12/2024 | Official LEZ name |
| 2 | 12/07–18/07/2025 | Petrol vehicle and motorbike ban |
| 3 | 01/07–07/07/2026 | Pilot scheme launch |
| 4 | 21/12–27/12/2026 | LEZ expansion and ride-hailing drivers |

## From search to saved comments

"Found" is the number of distinct posts from that week across all discovery runs. "Candidates" passed the shared topic filter. "Kept" were approved in manual review.

| Platform | Pilot | Found | Candidates | Kept | Posts with comments | Comments |
|---|---|---|---|---|---|---|
| TikTok | 1 | 0 | 0 | 0 | 0 | 0 |
| TikTok | 2 | 22 | 16 | 15 | 14 | 624 |
| TikTok | 3 | 14 | 12 | 12 | 7 | 803 |
| TikTok | 4 | 68 | 42 | 40 | 21 | 600 |
| Threads | 1 | 1,272 | 0 | 0 | 0 | 0 |
| Threads | 2 | 1,077 | 216 | 211 | 181 | 2,763 |
| Threads | 3 | 1,810 | 16 | 15 | 13 | 44 |
| Threads | 4 | 1,665 | 28 | 25 | 13 | 50 |
| **Total** | | **5,928** | **330** | **318** | **249** | **4,884** |

- **Threads search is noisy.** Only 260 of 5,824 posts found (4.5%) passed the filter.
- **TikTok search returns little.** It found only 104 videos in total, of which 70 passed the filter.
- **TikTok videos without saved comments:** 25 kept videos have none. All 25 were listed with 0 comments at discovery.
- **Threads posts without saved comments:** 44 kept posts have none. The reason is not recorded.

## Comment profile

| | TikTok | Threads |
|---|---|---|
| Comments | 2,027 | 2,857 |
| Median length, pilots 2 / 3 / 4 (words) | 12 / 6 / 6 | 17 / 18 / 26 |
| 3 words or fewer | 498 (25%) | 217 (8%) |
| Empty text | 28 | 13 |
| Repeated text | 140 | 109 |
| Contain a transport or emissions keyword | 744 (37%) | 1,332 (47%) |

The keyword line is a rough text match (xe, xăng, điện, phát thải, khí thải, ô nhiễm, Vành đai, cấm, sạc, buýt). It is not a measure of relevance: many on-topic replies use none of these words.

All saved comments are dated inside their pilot week.

### Concentration

A few posts supply much of the data, so their audiences weigh heavily in any result.

| Platform and pilot | Share of comments from the 5 largest posts |
|---|---|
| TikTok 2 | 485 of 624 (78%) |
| TikTok 3 | 792 of 803 (99%) |
| TikTok 4 | 438 of 600 (73%) |
| Threads 2 | 984 of 2,763 (36%) |

## Data quality

### Gaps in collection

1. **TikTok has no replies.** 354 saved comments report 1,244 replies between them, but no reply was saved. Reply collection is on by default, so this looks like a capture fault. The cause is not confirmed.
2. **Threads has only first-level replies.** Every record has depth 1.
3. **Threads likes and reply counts are missing.** `likes_count` is 0 on every comment, and `reply_count` is 0 on every comment and discovered post. These zeros mean "not captured".
4. **TikTok saved totals are far below the listed totals.** The kept videos listed 3,141 (pilot 2), 1,427 (pilot 3) and 1,613 (pilot 4) comments, against 624, 803 and 600 saved. Missing replies and comments dated outside the week are likely reasons; I did not measure how much each contributes.
5. **Threads pilots 3 and 4 are very thin.** It is not known whether these posts had few replies or the crawl missed them. Check a few posts by hand.

### Text and topic

- **Leftover page text in Threads.** 98 comments and the post text of 139 posts contain interface text or link previews ("Translate", "View activity", shop links). Clean this before any text analysis.
- **Missing post text in TikTok.** `post_context` is empty for some videos. Their captions are in the discovery CSV files.
- **Some off-topic material remains.** 318 of 330 candidates were kept, and some kept Threads posts only mention a ban or emissions in passing, for example a year-in-review post.
- **The filter can also miss posts.** In the first TikTok run for pilot 4, 5 of 15 rejected videos looked on topic (noted in the progress log).

### Pilot 1

- TikTok found no videos from that week.
- Threads found 1,272 posts, none of which passed the filter. Only one mentions "phát thải" and one "xe xăng".

The data cannot tell apart low discussion at the time from search tools that do not reach back that far.

## Next steps

1. Fix TikTok reply capture, then re-crawl pilots 2 to 4. A later crawl may not return the same comments.
2. Check a few Threads posts in pilots 3 and 4 against the live page.
3. Clean the Threads interface text.
4. Label a random sample of comments by hand to estimate how many are on topic.
5. Decide how to treat pilot 1, and whether to limit the weight of very large posts.
