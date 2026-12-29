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
turn  0 | ASR   91.18 ms | LLM  226.97 ms | TTS   92.49 ms | TTFB  410.64 ms | llm     
turn  1 | ASR   95.86 ms | LLM  190.13 ms | TTS   88.22 ms | TTFB  374.21 ms | llm     
turn  2 | ASR   96.65 ms | LLM  190.22 ms | TTS  103.09 ms | TTFB  389.96 ms | llm     
turn  3 | ASR  101.41 ms | LLM  198.30 ms | TTS  112.91 ms | TTFB  412.61 ms | llm     
```
