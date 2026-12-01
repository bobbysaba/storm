# One visitor's STORM session: the real app inside Xpra, served to the
# browser on port 14500. Built by demo/build.sh (see demo/README.md).
FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive

# Libraries the PyQt6 / QtWebEngine wheels expect from the system (the
# aarch64 wheels need glibc 2.39, hence Ubuntu 24.04), the session's
# broker, and fonts
RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates curl bzip2 gnupg mosquitto fonts-dejavu-core fonts-noto-core \
      libgl1 libegl1 libgbm1 libdrm2 libxshmfence1 libnss3 libnspr4 libasound2t64 libcups2t64 \
      libglib2.0-0t64 libdbus-1-3 libfontconfig1 \
      libxkbcommon0 libxkbcommon-x11-0 libxcomposite1 libxdamage1 libxrandr2 libxtst6 libxfixes3 \
      libxi6 libxext6 libxrender1 libx11-xcb1 libxkbfile1 libxss1 \
      libxcb-cursor0 libxcb-icccm4 libxcb-keysyms1 libxcb-shape0 libxcb-xinerama0 libxcb-randr0 \
      libxcb-render-util0 libxcb-image0 libxcb-xkb1 \
      libopus0 libwebp7 libwebpmux3 libwebpdemux2 libsnappy1v5 libminizip1t64 liblcms2-2 libtiff6 \
    && rm -rf /var/lib/apt/lists/*

# Xpra from xpra.org: Ubuntu's own is too old for the HTML5 client
RUN curl -fsSL https://xpra.org/xpra.asc -o /usr/share/keyrings/xpra.asc \
    && curl -fsSL https://raw.githubusercontent.com/Xpra-org/xpra/master/packaging/repos/noble/xpra.sources \
         -o /etc/apt/sources.list.d/xpra.sources \
    && apt-get update && apt-get install -y --no-install-recommends \
         xpra-server xpra-x11 xpra-html5 xvfb xauth \
    && rm -rf /var/lib/apt/lists/*

# STORM's conda environment, before the source so a code change reuses it
RUN curl -fsSL https://micro.mamba.pm/api/micromamba/linux-$(uname -m | sed 's/x86_64/64/')/latest \
      | tar -xj -C /usr/local bin/micromamba
ENV MAMBA_ROOT_PREFIX=/opt/conda
COPY envs/storm.yml /tmp/storm.yml
RUN micromamba create -y -f /tmp/storm.yml && micromamba clean -afy && rm /tmp/storm.yml
ENV PATH=/opt/conda/envs/storm/bin:$PATH
# Qt's system fontconfig loads Ubuntu's older libexpat first, and Python's
# pyexpat (so matplotlib, so radar) then fails on a missing symbol; conda's
# newer one serves both
ENV LD_PRELOAD=/opt/conda/envs/storm/lib/libexpat.so.1

RUN useradd --create-home storm
COPY --chown=storm:storm . /storm
USER storm
WORKDIR /storm

EXPOSE 14500
ENTRYPOINT ["/storm/demo/entrypoint.sh"]
