FROM postgres:16-alpine

RUN apk add --no-cache openssl
COPY backend/docker/sample-source-entrypoint.sh /usr/local/bin/easyquery-source-entrypoint
COPY backend/docker/init-sample-source.sh /docker-entrypoint-initdb.d/10-easyquery-sample.sh
RUN chmod 0755 /usr/local/bin/easyquery-source-entrypoint \
    /docker-entrypoint-initdb.d/10-easyquery-sample.sh

ENTRYPOINT ["/usr/local/bin/easyquery-source-entrypoint"]
