#!/bin/sh
set -eu

AUTH_CONF="/tmp/nginx-auth.conf"
HTPASSWD_FILE="/etc/nginx/auth/.htpasswd"

if [ -e "$HTPASSWD_FILE" ] || [ -L "$HTPASSWD_FILE" ]; then
    if [ ! -r "$HTPASSWD_FILE" ]; then
        echo "ERROR: $HTPASSWD_FILE exists but is not readable by UID $(id -u)" >&2
        exit 1
    fi
    if [ ! -s "$HTPASSWD_FILE" ]; then
        echo "ERROR: $HTPASSWD_FILE exists but is empty" >&2
        exit 1
    fi
    cat > "$AUTH_CONF" <<'EOF'
auth_basic "Homelab Hub";
auth_basic_user_file /etc/nginx/auth/.htpasswd;
EOF
    exit 0
fi

cat > "$AUTH_CONF" <<'EOF'
auth_basic off;
EOF
