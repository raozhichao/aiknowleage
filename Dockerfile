FROM public.ecr.aws/docker/library/python:3.13-slim-bookworm
WORKDIR /srv
COPY requirements.txt .
RUN --mount=type=bind,source=wheels,target=/wheels pip install --no-index --find-links=/wheels --no-cache-dir -r requirements.txt
COPY app/ app/
RUN mkdir /store && chown 10001:10001 /store
USER 10001:10001
ENV PYTHONDONTWRITEBYTECODE=1 KB_DATA=/store KB_SCANNER=bridge KB_PRODUCTION=1 KB_COOKIE_SECURE=1 KB_ADMIN_FILE=/run/kb/admin.txt
CMD ["python","-m","app.container"]
