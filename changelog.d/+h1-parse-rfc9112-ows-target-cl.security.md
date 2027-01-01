HTTP/1.1 request heads strip leading and trailing SP/HTAB from field values, reject request-target bytes outside VCHAR, and reject Content-Length values longer than 20 digits.
