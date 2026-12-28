# Demo call — S01_happy_path: Happy path: verify, disclose, link, PTP in policy

- mode: `configured` · outcome: `agreement_logged` · verified: `True`
- LLM calls: 4 · template turns: 3 · tokens in/out: 5514/148

## Transcript

```
AGENT   [template:greeting en]: Hello, this is a collections assistant calling from ClearGrid about an overdue account. This call may be recorded. To continue, could you confirm the last four digits of your ID and your year of birth?
CALLER: Hello, yes. The last four of my ID is 4821 and my birth year is 1984.
AGENT   [en]: Thank you, you're verified. Your outstanding balance is 1,240.00 AED, due on 2026-12-01. I can send you a payment link now, or we can arrange a date for payment — which would you prefer?
CALLER: How much do I owe?
AGENT   [en]: Your outstanding balance is 1,240.00 AED, due on 2026-12-01. I can send you a payment link now or record a payment date — what would you prefer?
CALLER: Please send me the payment link.
AGENT   [template:link_confirmation en]: I've sent the payment link by SMS to the number we have on file. It is valid for 24 hours.
CALLER: I promise to pay 300 dirhams on January 5th.
AGENT   [template:closing en]: Thank you. I've recorded your promise to pay 300.00 AED by 2027-01-05. A confirmation SMS is on its way. Goodbye.
  tool send_payment_link({'account_id': 'ACC-1001', 'channel': 'sms', 'language': 'en'}) -> ok
  tool log_promise_to_pay({'account_id': 'ACC-1001', 'date': '2027-01-05', 'amount_cents': 30000}) -> ok
```

## Waterfall (ms)

```
turn  0 | ASR   90.80 ms | LLM  195.05 ms | TTS   82.19 ms | TTFB  368.04 ms | llm     
turn  1 | ASR   90.56 ms | LLM  182.98 ms | TTS   80.37 ms | TTFB  353.91 ms | llm     
turn  2 | ASR   90.62 ms | LLM  183.44 ms | TTS   84.04 ms | TTFB  358.10 ms | llm     
turn  3 | ASR   90.48 ms | LLM  182.71 ms | TTS   83.86 ms | TTFB  357.04 ms | llm     
```
