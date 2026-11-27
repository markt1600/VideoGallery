"""Read-only health check of the running local server."""
import json
import urllib.request
import http.cookiejar

jar=http.cookiejar.CookieJar()
opener=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
with opener.open('http://127.0.0.1:8765/', timeout=10) as response:
    print('Home:', response.status, 'Local Reel' in response.read().decode())
for endpoint in ('status','videos','people','folders'):
    with opener.open('http://127.0.0.1:8765/api/'+endpoint,timeout=10) as response:
        result=json.load(response)
        print(endpoint, json.dumps(result))
