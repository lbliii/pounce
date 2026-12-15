Sync HTTP workers now close a connection after a failed partial write instead of retrying the entire response and potentially sending duplicate bytes.
