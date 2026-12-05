"""What STORM decides, apart from how it is shown.

A session owns one concern's state and rules (what is switched on, what gets
fetched, what a click leads to) and says what happened with
`core.events.Event`s. It imports no Qt and draws nothing. The Qt window
(ui/app) and the web server each subscribe to the same events and turn them
into widgets or map calls, so a rule is written once.

Events fire in the thread that caused them: a command's caller, or a feed's
worker. The Qt side repeats them as signals (ui/feeds/sessions.py).
"""
