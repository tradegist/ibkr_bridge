FROM docker:29.10.2-cli@sha256:cc8dfc3346c62e18fef4a763004e6a4a09edbe23c2796b5a531bc416fea27439 AS docker-cli

FROM alpine:3.25.1@sha256:deacde40308b959536d03736c06b3d40e090189155a25fe244ec5c606cf9dc2e
COPY --from=docker-cli /usr/local/bin/docker /usr/local/bin/docker
RUN apk add --no-cache busybox-extras curl jq && mkdir -p /var/www/cgi-bin
COPY start-gateway.sh /var/www/cgi-bin/start-gateway
COPY gateway-status.sh /var/www/cgi-bin/gateway-status
COPY monitor-gateway.sh /usr/local/bin/monitor-gateway
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /var/www/cgi-bin/* /usr/local/bin/monitor-gateway /entrypoint.sh
EXPOSE 9000
CMD ["/entrypoint.sh"]
