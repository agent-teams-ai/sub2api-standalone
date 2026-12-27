#!/usr/bin/env bash
# Render only. Sending the message is an explicit workflow opt-in.
set -euo pipefail
: "${RELEASE_TAG:?}" "${RELEASE_VERSION:?}" "${RELEASE_IMAGE:?}" "${RELEASE_REPOSITORY:?}"

tag_message=$(printf '%s' "${TAG_MESSAGE:-}" | sed 's/\([_*`\[]\)/\\\1/g')
if [[ ${#tag_message} -gt 3500 ]]; then tag_message="${tag_message:0:3500}..."; fi

printf '🚀 *Sub2API 新版本发布！*\n\n📦 版本号: `%s`\n\n' "$RELEASE_VERSION"
if [[ -n "$tag_message" ]]; then printf '%s\n\n' "$tag_message"; fi
printf '🐳 *Docker 部署:*\n```bash\n'
if [[ -n ${DOCKERHUB_USERNAME:-} && ${DOCKERHUB_USERNAME:-} != skip ]]; then
  printf '# Docker Hub\ndocker pull %s/sub2api:%s\n# GitHub Container Registry\n' "$DOCKERHUB_USERNAME" "$RELEASE_VERSION"
fi
printf 'docker pull %s:%s\n```\n\n' "$RELEASE_IMAGE" "$RELEASE_VERSION"
printf '🔗 *相关链接:*\n• [GitHub Release](https://github.com/%s/releases/tag/%s)\n' "$RELEASE_REPOSITORY" "$RELEASE_TAG"
if [[ -n ${DOCKERHUB_USERNAME:-} && ${DOCKERHUB_USERNAME:-} != skip ]]; then
  printf '• [Docker Hub](https://hub.docker.com/r/%s/sub2api)\n' "$DOCKERHUB_USERNAME"
fi
printf '• [GitHub Packages](https://github.com/%s/pkgs/container/sub2api)\n\n#Sub2API #Release #%s\n' "${RELEASE_REPOSITORY%%/*}" "${RELEASE_TAG//./_}"
