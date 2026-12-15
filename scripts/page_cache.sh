# shellcheck shell=bash
# Sourced by scripts/acceptance.sh, and by tests/test_page_cache.py.
#
# page_cache_hit <url>: request a page until the portal serves it from
# its page cache, and print the x-nextjs-cache value of every request,
# space-separated ("-" for no header, "error" for no answer). Succeeds on
# HIT and on nothing else.
#
# The caller has just rendered the page. Next 14 answers that render
# with MISS before it has written the page to its cache, and a request
# for the same page that arrives while the write is under way joins the
# render and gets its MISS as well. So the requests are spaced out:
# PAGE_CACHE_TRIES of them (default 10), PAGE_CACHE_PAUSE seconds apart
# (default 0.5), about 5 seconds a page at most. A page whose cache
# write fails is still a MISS after the last request.
page_cache_hit() {
  local url=$1 tries=${PAGE_CACHE_TRIES:-10} pause=${PAGE_CACHE_PAUSE:-0.5}
  local seen="" cache headers n=0
  while [ "$n" -lt "$tries" ]; do
    n=$((n + 1))
    [ "$n" -gt 1 ] && sleep "$pause"
    if headers=$(curl -fsS --max-time 60 -D - -o /dev/null "$url"); then
      cache=$(printf '%s\n' "$headers" | tr -d '\r' | sed -n 's/^x-nextjs-cache:[[:space:]]*//Ip' | head -n 1)
      cache=${cache:--}
    else
      cache=error
    fi
    seen="$seen $cache"
    if [ "$cache" = HIT ]; then
      printf '%s\n' "${seen# }"
      return 0
    fi
  done
  printf '%s\n' "${seen# }"
  return 1
}
