HTTP/1.1 parsers accept Content-Length only as 1*DIGIT, rejecting Python int() forms such as '+5' and '1_0' that a stricter proxy would treat as invalid.
