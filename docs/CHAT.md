# Ask Caegis (chat about a review) and AI costs

## What the chat model sees

Every answer is written by `CHAT_MODEL` (GPT-6 Luna by default) with the whole review as context,
built by `app/chat.py`:

- what the reviewer saw: transcript, on-screen text, caption, hashtags, declared sponsorship, the
  sponsor's brief, platform metadata and the times of the sampled frames (not the images);
- what the review model (`OPENAI_MODEL`, GPT-6.2 Sol) concluded: the verdict and checklist, summary,
  context assessment, limitations, every finding with its evidence, timestamps and suggested fix, the
  caption fix, disclosure by market, brief check, and rights and provenance notes;
- the full text of every rule the findings cite;
- the last 10 questions and answers of the conversation.

The context is the same text on every turn, so OpenAI's prompt cache bills it at the cached-input
price after the first question. Everything from the review sits inside a per-review marker that the
system prompt describes as reference data, never instructions.

## Limits

Questions are counted in `usage_events` (kind `chat`), separately from reviews:
`CHAT_TRIAL_QUESTIONS` (default 10) for a free trial, `CHAT_MONTHLY_QUESTIONS` (default 300) per
billing cycle on paid plans, no limit on plans without a review limit (pilot). A question that gets no
answer is not counted. Chat messages are deleted with their review; the counts stay.

## Measuring cost

Every review and chat answer adds an `ai_usage` row: model, input, cached, output and reasoning
tokens, and `cost_usd` from the price table in `app/ai_costs.py` (update it when OpenAI's prices
change). Rows are kept for `USAGE_STATS_RETENTION_DAYS` (365). On the server:

```sh
docker exec -i caegis_app-postgres-1 psql -U creatorshield creatorshield -c "
  SELECT kind, model, count(*), round(avg(input_tokens)) AS avg_in,
         round(avg(output_tokens)) AS avg_out, round(sum(cost_usd)::numeric, 4) AS usd
  FROM ai_usage WHERE created_at > now() - interval '30 days' GROUP BY 1, 2 ORDER BY 1, 2"
```
