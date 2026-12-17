# Invoice reconciliation demo

Use a fresh local database and the synthetic rows below. This exercise does
not connect to a bank, send messages, or post accounting entries.

```bash
demo_dir=$(mktemp -d)
python3 run.py --port 8123 --db "$demo_dir/reconciliation.db"
```

Open [Invoice reconciliation](http://localhost:8123/project_q05).

## Import and review the repeated payment

Select **invoices** in the Dataset menu, paste the CSV, and select
**Ingest CSV**:

```csv
invoice_id,customer,amount,issued_date,due_date
DEMO-INV-1,Example Sheet Metal,100.00,2026-10-01,2026-10-31
```

The invoice upload opens the queue. Select **Upload / run match** to return.

Select **payments** and ingest the next CSV. The second row repeats
the first on purpose:

```csv
payment_id,invoice_ref,customer,amount,paid_date,note
DEMO-PAY-1,DEMO-INV-1,Example Sheet Metal,60.00,2026-10-15,Synthetic payment
DEMO-PAY-1,DEMO-INV-1,Example Sheet Metal,60.00,2026-10-15,Synthetic payment
```

The result says **Skipped 1 repeated payment row(s) in this upload.** Follow
the link to open duplicate-payment exceptions. The queue contains one
`duplicate_payment` case and does not show other exception types.

## Work the case without losing your place

Open the duplicate case and change it to **investigating**. The case
history records the transition. Use **Back to queue**: the original
`state=open&kind=duplicate_payment` filter is still applied, so the
moved case no longer appears. Select **investigating** with the same kind
to find it again. After reviewing the repeat, mark the case **resolved**.
These transitions change the review status, not the payment amount.

## Match and verify the totals

Return to [Invoice reconciliation](http://localhost:8123/project_q05) and
select **Run match**. The single stored payment matches the exact invoice
reference. Open [Reports](http://localhost:8123/project_q05/reports):
invoiced is **$100.00**, paid and matched-paid are **$60.00**, and
outstanding is **$40.00**. There is a separate partial-payment case in the
open queue. The duplicate is not counted twice.

For a fuller scoring and aging example, use the separate fresh-database
fixture in [the test plan](TEST_PLAN.md#1-hand-built-fixture-the-core).
Candidate scores support review; they are not guarantees of correct
matching. Operator names in this demo are labels, not authenticated identities.
