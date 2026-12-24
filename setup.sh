#!/bin/bash

# Home Aid Kit Manager Setup Script

echo "🏠 Setting up Home Aid Kit Manager..."

# Check if Docker is installed
if ! command -v docker &> /dev/null; then
    echo "❌ Docker is not installed. Please install Docker first."
    exit 1
fi

# Check if Docker Compose is installed
if ! command -v docker-compose &> /dev/null; then
    echo "❌ Docker Compose is not installed. Please install Docker Compose first."
    exit 1
fi

# The placeholder in backend/.env.example. The backend refuses to start with it.
EXAMPLE_SECRET_KEY="your-secret-key-change-in-production"

# Print a random 64-character hex key (openssl, or Python where openssl is missing)
generate_secret_key() {
    if command -v openssl &> /dev/null; then
        openssl rand -hex 32
    else
        python3 -c 'import secrets; print(secrets.token_hex(32))'
    fi
}

# Print the SECRET_KEY set in backend/.env, without quotes, spaces or a comment.
# Prints nothing when it is missing or empty.
current_secret_key() {
    sed -n -E 's/^[[:space:]]*(export[[:space:]]+)?SECRET_KEY[[:space:]]*=//p' backend/.env \
        | tail -n 1 | sed -E 's/[[:space:]]+#.*$//' | tr -d "\"'[:space:]"
}

# Succeeds once the backend answers; gives up after about a minute
wait_for_backend() {
    for _ in $(seq 30); do
        if docker-compose exec -T backend python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health', timeout=5)" &> /dev/null; then
            return 0
        fi
        sleep 2
    done
    return 1
}

# Create .env file if it doesn't exist, with a random SECRET_KEY
if [ ! -f backend/.env ]; then
    echo "📝 Creating backend environment file..."
    secret_key=$(generate_secret_key)
    if [ -z "$secret_key" ]; then
        echo "❌ Could not generate a SECRET_KEY (openssl or python3 is needed)."
        exit 1
    fi
    sed "s|^SECRET_KEY=.*|SECRET_KEY=${secret_key}|" backend/.env.example > backend/.env
    # In case the example file has no SECRET_KEY line to replace
    grep -q "^SECRET_KEY=${secret_key}\$" backend/.env || echo "SECRET_KEY=${secret_key}" >> backend/.env
else
    secret_key=$(current_secret_key)
    if [ -z "$secret_key" ] || [ "$secret_key" = "$EXAMPLE_SECRET_KEY" ]; then
        echo "❌ backend/.env has no SECRET_KEY, or still the example one, and the backend will not start with it."
        echo "   Set SECRET_KEY in backend/.env to a random value, for example the output of: openssl rand -hex 32"
        echo "   Everyone has to sign in again after the key changes."
        exit 1
    fi
fi

# Create PostgreSQL initialization script
mkdir -p backend/sql
cat > backend/sql/init.sql << 'EOF'
-- Enable pg_trgm extension for fuzzy search
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- Create database (already handled by Docker environment)
EOF

echo "🐳 Starting services with Docker Compose..."
docker-compose up -d postgres redis

echo "⏳ Waiting for PostgreSQL to be ready..."
sleep 10

echo "🔧 Running database migrations..."
docker-compose run --rm backend alembic upgrade head

echo "🚀 Starting all services..."
docker-compose up -d

echo "⏳ Waiting for the backend to answer..."
if ! wait_for_backend; then
    echo "❌ The backend did not start. See why with: docker-compose logs backend"
    exit 1
fi

echo "✅ Setup complete!"
echo ""
echo "📋 Service Information:"
echo "• Frontend: http://localhost"
echo "• Backend API: http://localhost/api"
echo "• API Documentation: http://localhost/api/docs"
echo "• PostgreSQL: hate.local:5432"
echo "• Redis: hate.local:6379"
echo ""
echo "🛠️ Development Commands:"
echo "• View logs: docker-compose logs -f"
echo "• Stop services: docker-compose down"
echo "• Restart services: docker-compose restart"
echo "• Access backend shell: docker-compose exec backend bash"
echo ""
echo "📖 See README.md for more information."
