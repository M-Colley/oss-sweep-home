# Local model trial

The [input](task.json) describes a fictional MIT-licensed pagination example. The [result](result.json) is a real proposal from Qwen2.5-Coder-0.5B-Instruct Q4_K_M running on a Windows CPU with llama.cpp b13368, four threads and an 8,192-token context. The first prompt produced an unchanged function. The client rejected it. The released prompt shows the edit format using an unrelated percentage example.

| Observation | Result |
| --- | ---: |
| Input tokens including the template | 272 |
| Output tokens reserved | 1,800 |
| Package limit of 2,071 | Refused before generation |
| Package limit of 2,072 | One generation |
| Output tokens used | 56 |
| Total tokens charged to the ledger | 328 |
| Repeated assignment on the same ledger | No second generation |

This is one synthetic task. Different models, templates and software versions can change the input count and patch. The repeated trials used separate temporary test profiles. Volunteers should keep their normal ledger.

Run the [reviewer test](reviewer.py) in [the verifier](../../VERIFY.md) with the two JSON files. The original drops a partial page. The candidate must return the correct result for all 2,020 combinations of 0 through 100 items and 1 through 20 items per page. The test uses a range of offsets as an independent reference. The result file preserves the model's original unverified status. Keep the verification report separate.

To repeat inference, follow [the local setup](../../LOCAL.md) and open the task in **Work package**. Save to a new filename. Never execute arbitrary model output on the host. The fixture uses an illustrative commit identifier. It cannot authorize upstream publication.
