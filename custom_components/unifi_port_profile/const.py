"""Constants of the UniFi Port Profile integration."""

import logging

DOMAIN = "unifi_port_profile"
OFFICIAL_DOMAIN = "unifi"

LOGGER = logging.getLogger(__package__)

# Keys of the config entry data that Home Assistant does not define
CONF_CERTIFICATE = "certificate"
CONF_SITE = "site"

DEFAULT_PORT = 443
