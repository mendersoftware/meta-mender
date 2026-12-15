FILESEXTRAPATHS:prepend := "${THISDIR}/files:"
SRC_URI:append = " file://server.crt"

do_compile() {
    DEFAULT_CERT_MD5="3884e96181e61fe37f0892d7f81d6f5d"

    if [ "$(md5sum ${UNPACKDIR}/server.crt | awk '{ print $1 }')" = $DEFAULT_CERT_MD5 ]; then
        bbwarn "You are building with the default server certificate, which is not intended for production use"
    fi
}
