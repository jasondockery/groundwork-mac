# syntax=docker/dockerfile:1.29@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
FROM ubuntu:26.04@sha256:a8417def3fc37c2d8cf513fe69ef871d415a45a27847779fae461c5047710edd AS base

ENV DEBIAN_FRONTEND=noninteractive
ENV LANG=en_US.UTF-8
ENV LC_ALL=en_US.UTF-8

RUN apt-get update && apt-get install -y --no-install-recommends \
    zsh git curl wget ca-certificates locales sudo unzip tar gzip xz-utils gnupg \
    tmux neovim ripgrep fd-find bat fzf jq shellcheck build-essential \
  && ln -sf "$(command -v fdfind)" /usr/local/bin/fd \
  && ln -sf "$(command -v batcat)" /usr/local/bin/bat \
  && locale-gen en_US.UTF-8 \
  && rm -rf /var/lib/apt/lists/*

COPY docker/install-headless-tools.sh /tmp/install-headless-tools.sh
RUN --mount=type=secret,id=github_token bash /tmp/install-headless-tools.sh && rm /tmp/install-headless-tools.sh

ARG USER=dev
ARG USER_UID=1000
ARG USER_GID=$USER_UID
RUN set -eux; \
  if getent group "$USER_GID" >/dev/null; then \
    existing_group="$(getent group "$USER_GID" | cut -d: -f1)"; \
    if [ "$existing_group" != "$USER" ]; then groupmod -n "$USER" "$existing_group"; fi; \
  else \
    groupadd --gid "$USER_GID" "$USER"; \
  fi; \
  if getent passwd "$USER_UID" >/dev/null; then \
    existing_user="$(getent passwd "$USER_UID" | cut -d: -f1)"; \
    if [ "$existing_user" != "$USER" ]; then userdel -r "$existing_user" 2>/dev/null || userdel "$existing_user"; fi; \
  fi; \
  useradd --uid "$USER_UID" --gid "$USER_GID" -m -s /usr/bin/zsh "$USER"; \
  echo "$USER ALL=(ALL) NOPASSWD:ALL" > "/etc/sudoers.d/$USER"; \
  chmod 0440 "/etc/sudoers.d/$USER"

USER $USER
WORKDIR /home/$USER
RUN mkdir -p /home/$USER/.config/chezmoi
# Keep repository runtime shims before package-manager binaries for direct commands.
ENV PATH=/home/$USER/.local/bin:/home/$USER/.cargo/bin:/home/$USER/.local/share/mise/shims:/home/linuxbrew/.linuxbrew/bin:/home/linuxbrew/.linuxbrew/sbin:$PATH

RUN sh -c "$(curl -fsSL https://get.chezmoi.io)" -- -b /home/$USER/.local/bin
# chezmoi --source /opt/groundwork reads .chezmoiroot and then home/. Copy only
# that source. A docs, script, or workflow change must not rebuild the apply
# layer: on main's 2026-10-28 docker-build (run 40700178469) `COPY .` missed
# the cache and `chezmoi apply` took 267s, then exporting the new layer took
# 175s. The install-headless-tools layer above was already cached.
COPY --chown=$USER:$USER .chezmoiroot /opt/groundwork/.chezmoiroot
COPY --chown=$USER:$USER .chezmoiversion /opt/groundwork/.chezmoiversion

# Keep the frequently invalidated chezmoi-apply stage separate from `base` so
# CI exports only the stable ~1 GB base layers to the GHA cache instead of
# uploading a multi-gigabyte apply layer on every main merge under home/.
FROM base AS final
COPY --chown=$USER:$USER home /opt/groundwork/home
COPY --chown=$USER:$USER docker/chezmoi.headless.toml /home/$USER/.config/chezmoi/chezmoi.toml
# The run_after hooks resolve GitHub releases; CI passes its token as a BuildKit
# secret so the lookup is authenticated. The env exists only for this RUN and is
# never written to the image config, history, or a layer.
# Remove throwaway download caches (Homebrew bottles/casks, mise tarballs, apt
# lists) in the same layer so `docker load` and the GHA cache do not serialize
# gigabytes of already-extracted archives.
RUN --mount=type=secret,id=github_token,env=GITHUB_TOKEN chezmoi --source /opt/groundwork apply && rm -rf "$HOME/.cache/Homebrew" "$HOME/.cache/mise" && sudo rm -rf /var/lib/apt/lists/*
# The smoke entrypoint is not chezmoi source. Copy it after apply so a script
# edit does not rebuild the apply layer.
COPY --chown=$USER:$USER scripts/smoke-docker-image /opt/groundwork/scripts/smoke-docker-image
COPY --chown=$USER:$USER scripts/test-developer-tool-visibility /opt/groundwork/scripts/test-developer-tool-visibility
COPY --chown=$USER:$USER scripts/.developer-tool-surface-test.zsh /opt/groundwork/scripts/.developer-tool-surface-test.zsh

CMD ["zsh"]
