---
title: Preparing a VPS
description: Set up a fresh Ubuntu server for Prospektor, with a firewall, Docker and a Caddy reverse proxy.
---

This page prepares a fresh server for the [Docker Compose](./docker-compose.md) install: a sudo user, SSH
keys, a firewall, automatic security updates, Docker, swap and an HTTPS reverse proxy. Any provider
works. Pick a machine with 4 GB of RAM and Ubuntu LTS (24.04 at the time of writing).

## Point the domain at the server

Create a DNS `A` record (and `AAAA` if the server has IPv6) for the host you will use, for example
`leads.example.com`, pointing at the server's address. Do it first: the certificate can only be issued
once the name resolves.

## A user with sudo, and SSH keys only

As root, create a user and give it your public key:

```sh
adduser deploy
usermod -aG sudo deploy
mkdir -p /home/deploy/.ssh
cp /root/.ssh/authorized_keys /home/deploy/.ssh/
chown -R deploy:deploy /home/deploy/.ssh
chmod 700 /home/deploy/.ssh && chmod 600 /home/deploy/.ssh/authorized_keys
```

Open a second terminal and check that `ssh deploy@leads.example.com` works. Then turn off password and
root logins in `/etc/ssh/sshd_config`:

```text
PermitRootLogin no
PasswordAuthentication no
```

```sh
sudo systemctl restart ssh
```

## Firewall

```sh
sudo ufw allow OpenSSH
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw enable
```

Ports Docker publishes bypass ufw. That is why `compose.yml` publishes the web app on `127.0.0.1:3220`
only, and publishes nothing else. Leave `PROSPEKTOR_WEB_BIND` at `127.0.0.1` unless you mean to expose
the web container directly.

## Automatic security updates

```sh
sudo apt update && sudo apt upgrade -y
sudo apt install -y unattended-upgrades
sudo dpkg-reconfigure --priority=low unattended-upgrades
```

## Docker

Install Docker Engine and the Compose plugin from Docker's own repository, following
[Install Docker Engine on Ubuntu](https://docs.docker.com/engine/install/ubuntu/). Then let your user
run it without sudo, and log in again:

```sh
sudo usermod -aG docker deploy
docker compose version
```

## Swap

A little swap keeps a memory spike (an export, a large region) from triggering the OOM killer:

```sh
sudo fallocate -l 2G /swapfile
sudo chmod 600 /swapfile
sudo mkswap /swapfile
sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
```

Now follow [Docker Compose](./docker-compose.md) up to `docker compose up -d`, then come back here for
the proxy.

## Reverse proxy with Caddy

The browser must reach the web app and the API on one host over HTTPS: `/api` goes to `api:8220`
without stripping the path, everything else goes to `web:3220`. [Caddy](https://caddyserver.com) gets
and renews the Let's Encrypt certificate by itself.

With `compose.yml`, only `web` publishes a port (`127.0.0.1:3220`). `api` only exposes 8220 on the
compose network `internal`. So there are two ways to set up the proxy.

### Recommended: Caddy on the compose network

Caddy runs as one more compose service, joined to `internal`, so it can reach `api` and `web` by name.
In the directory that holds `compose.yml`, create `Caddyfile`:

```text
leads.example.com {
	handle /api/* {
		reverse_proxy api:8220 {
			flush_interval -1
		}
	}
	handle {
		reverse_proxy web:3220
	}
}
```

`flush_interval -1` sends each chunk on immediately, so the live search stream
(`text/event-stream`) is never buffered.

Then create `compose.override.yml` next to it. Compose reads this file automatically together with
`compose.yml`:

```yaml
services:
  caddy:
    image: caddy:2
    restart: unless-stopped
    ports:
      - "80:80"
      - "443:443"
      - "443:443/udp"
    volumes:
      - ./Caddyfile:/etc/caddy/Caddyfile:ro
      - caddy-data:/data
      - caddy-config:/config
    networks: [internal]
    depends_on: [api, web]

volumes:
  caddy-data: {}
  caddy-config: {}
```

```sh
docker compose up -d
docker compose logs -f caddy      # watch the certificate being issued
```

The API believes `X-Forwarded-For` only from `PROSPEKTOR_TRUSTED_PROXIES`, which by default lists the
private ranges Docker networks use, so the API sees real client addresses through Caddy.

### Simple: Caddy on the host

If you already run Caddy on the host (installed with `apt`), send everything to the web container. The
web app forwards `/api` to the API itself:

```text
leads.example.com {
	reverse_proxy 127.0.0.1:3220 {
		flush_interval -1
	}
}
```

```sh
sudo systemctl reload caddy
```

This works, with two costs: every API call takes an extra hop through the web app, and the web app's
forward closes a live search stream that stays silent for 30 seconds. The API sends a keep-alive every
15 seconds, so streams normally survive, but the compose-network setup above has neither cost.

The same split applies to any other proxy (nginx, Traefik): route `/api` to the API without stripping
the path, route the rest to the web app, keep both on one host, and turn off response buffering for
the API.

## Check it

```sh
curl -fsS https://leads.example.com/api/v2/ready     # {"status":"ok"}
curl -sI http://leads.example.com/ | head -1         # a redirect to https
```

Then go back to [Docker Compose](./docker-compose.md#7-create-the-first-account-and-an-admin) to create the
first account.
