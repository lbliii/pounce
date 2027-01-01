Static file metadata cache operations are locked so shared thread workers on free-threaded Python no longer crash with KeyError under concurrent requests.
