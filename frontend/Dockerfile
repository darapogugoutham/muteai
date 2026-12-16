FROM node:22-bookworm-slim

WORKDIR /app
COPY package.json package-lock.json /app/
COPY frontend/package.json /app/frontend/package.json
RUN npm ci
COPY frontend /app/frontend

EXPOSE 5173
CMD ["npm", "run", "dev", "--workspace", "frontend", "--", "--host", "0.0.0.0"]
