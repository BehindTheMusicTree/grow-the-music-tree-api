import gc

from django.urls import get_resolver

preload_app = True


def when_ready(server):
    # Load the views before the workers fork, then keep the GC from writing to the pages they share.
    _ = get_resolver().url_patterns
    gc.collect()
    gc.freeze()
