# DraftBoard

Real-Time Collaborative Document Review Platform

## Project objective

Build a full-stack platform where multiple users can upload images and PDFs, annotate specific regions, leave threaded comments, collaborate in real time, upload revised versions, and track feedback through resolution.

## Provisional technical stack

Introduce each technology only when the current functionality needs it.

- Python and FastAPI for the backend
- React and TypeScript for the frontend
- PostgreSQL for persistent data
- Redis for real-time messaging and presence management
- WebSockets for live collaboration
- Celery for background document processing
- S3-compatible object storage for uploaded files
- PDF.js and the Canvas API for document rendering and annotations
- Docker for containers
- GitHub Actions for CI/CD

## Development guidelines

- Build incrementally, starting with working functionality.
- Keep the design simple. Avoid overengineering and unnecessary architectural abstractions.
- Ask for approval before making major architectural decisions.
- Explain important technical decisions and their trade-offs.
- Test each feature before moving to the next.
- When debugging, identify and address the root cause. Avoid temporary patches.
- Never expose credentials or commit secrets.
- Keep documentation up to date as the project evolves.

## Learning goals

Use the project to teach AI-assisted software development, debugging, real-time systems, and technology integration. Explain how evidence guides debugging and how the technologies work together.
