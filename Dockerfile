FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1

ARG WORK_DIR=sakapancafe
ARG WORK_USER=appuser
ARG USER_UID=1000
ARG USER_GID=1000

ENV PATH="$PATH:/home/$WORK_USER/.local/bin"

RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential libpq-dev sudo \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid $USER_GID $WORK_USER \
    && useradd --uid $USER_UID --gid $USER_GID -m $WORK_USER \
    && echo "$WORK_USER ALL=(root) NOPASSWD:ALL" > /etc/sudoers.d/$WORK_USER \
    && chmod 0440 /etc/sudoers.d/$WORK_USER

USER $WORK_USER

RUN mkdir -p /home/$WORK_USER/$WORK_DIR
WORKDIR /home/$WORK_USER/$WORK_DIR

COPY --chown=$WORK_USER:$WORK_USER requirements.txt /home/$WORK_USER/$WORK_DIR/requirements.txt
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r /home/$WORK_USER/$WORK_DIR/requirements.txt

COPY --chown=$WORK_USER:$WORK_USER . /home/$WORK_USER/$WORK_DIR
