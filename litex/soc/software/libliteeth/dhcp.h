#ifndef __DHCP_H
#define __DHCP_H

#include <stdint.h>

int dhcp_resolve(const uint8_t *macaddr, uint32_t *ip_address,
		 uint32_t *boot_server);

#endif /* __DHCP_H */
