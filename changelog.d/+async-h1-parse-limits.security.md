The default async worker rejects requests that carry both Content-Length and Transfer-Encoding, and enforces max_headers and max_header_size, matching the sync thread workers.
