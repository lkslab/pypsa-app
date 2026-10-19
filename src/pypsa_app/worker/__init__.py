"""The worker: claims jobs from the ``jobs`` table and runs each in a child process.

``loop`` is the claim, lease and supervision loop, ``child`` the per-job process
entry, ``__main__`` the server-mode service.
"""
