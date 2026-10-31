# Local git server image for the demo.
#
# Why this exists: alpine/git does not ship git-daemon (Alpine splits it into a
# separate package), and a plain static file server only speaks Git's *dumb*
# HTTP protocol, which cannot serve ArgoCD's fetch-by-SHA. So the demo builds
# this 8 MB image once, loads it into kind, and speaks the smart git:// protocol.
FROM alpine:3.20

RUN apk add --no-cache git-daemon

EXPOSE 9418

ENTRYPOINT ["git", "daemon", \
    "--base-path=/srv", \
    "--export-all", \
    "--reuseaddr", \
    "--informative-errors", \
    "--verbose"]
