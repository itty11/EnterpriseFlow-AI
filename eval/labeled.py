"""Hand-written, labelled complaint texts for classifier evaluation (NOT generated from the seed
templates, so the comparison is not circular). A few are deliberately ambiguous."""
LABELED = [
    # PAYMENT
    ("My credit card was billed twice this month for the same subscription", "PAYMENT"),
    ("Checkout rejected my card three times but my bank shows no problem", "PAYMENT"),
    ("There is an unknown charge of $49 on my statement", "PAYMENT"),
    ("I paid but the system says the payment is still pending", "PAYMENT"),
    ("The invoice total is wrong, I was overcharged", "PAYMENT"),
    ("Money left my bank account but no order confirmation was created", "PAYMENT"),
    # REFUND
    ("I sent the shoes back three weeks ago and still have no money back", "REFUND"),
    ("You promised a refund for the cancelled package and nothing has arrived", "REFUND"),
    ("The refund I got was only half of what I paid", "REFUND"),
    ("Waiting for my reimbursement since the return was approved", "REFUND"),
    ("Credit for the returned item never showed up on my card", "REFUND"),
    ("Where is my refund? Support said 5 days and it has been 12", "REFUND"),
    # DELIVERY
    ("The courier left my parcel at a neighbour's house without telling me", "DELIVERY"),
    ("Tracking has not moved for a week", "DELIVERY"),
    ("The box arrived crushed and the item is broken", "DELIVERY"),
    ("My order was shipped to my old address even though I updated it", "DELIVERY"),
    ("The delivery slot was missed and nobody called me", "DELIVERY"),
    ("I paid for express shipping but it took ten days", "DELIVERY"),
    # TECHNICAL
    ("The checkout page freezes on my phone", "TECHNICAL"),
    ("I get a blank screen after the latest update", "TECHNICAL"),
    ("Search on your website returns nothing for any keyword", "TECHNICAL"),
    ("The app logs me out every few minutes", "TECHNICAL"),
    ("Cannot upload photos of the damaged item, the form throws an error", "TECHNICAL"),
    ("The dark mode setting does not save", "TECHNICAL"),
    # ACCOUNT_ACCESS
    ("I forgot my password and the reset link has expired", "ACCOUNT_ACCESS"),
    ("My account was suspended without any explanation", "ACCOUNT_ACCESS"),
    ("Cannot sign in with my email since yesterday", "ACCOUNT_ACCESS"),
    ("I did not receive the verification code to log in", "ACCOUNT_ACCESS"),
    ("Someone changed my email address and I am locked out", "ACCOUNT_ACCESS"),
    ("My profile shows another person's orders", "ACCOUNT_ACCESS"),
    # OTHER
    ("Your staff were rude during the phone call", "OTHER"),
    ("I want to update my newsletter preferences", "OTHER"),
    ("Your store opening hours on Google are wrong", "OTHER"),
    ("I would like to suggest a loyalty programme", "OTHER"),
    ("The warranty terms are confusing", "OTHER"),
    ("Please delete my personal data", "OTHER"),
]
