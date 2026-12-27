# Gunicorn production configuration for AGRIFY
bind = "0.0.0.0:5000"
workers = 2
threads = 4
timeout = 30  # Reduced from 120s: Gemini now has a 25s explicit timeout, so
              # workers should never block longer than ~27s. 30s matches the
              # frontend request timeout and prevents worker exhaustion.
keepalive = 5
accesslog = "-"
errorlog = "-"
loglevel = "info"
