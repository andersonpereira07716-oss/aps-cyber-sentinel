module.exports = {
  apps: [
    {
      name: "samaritan-ui",
      script: "python3",
      args: "-m http.server 8081 --bind 127.0.0.1",
      cwd: "/data/data/com.termux/files/home/samaritan",
      autorestart: true,
      max_restarts: 10
    },
    {
      name: "samaritan-bridge",
      script: "python3",
      args: "audit_server.py",
      cwd: "/data/data/com.termux/files/home/samaritan",
      autorestart: true,
      max_restarts: 10,
      env: {
        PYTHONUNBUFFERED: "1"
      }
    },
    {
      name: "samaritan-hardened",
      script: "python3",
      args: "hardened_ui.py",
      cwd: "/data/data/com.termux/files/home/samaritan",
      autorestart: true,
      max_restarts: 10
    }
  ]
};
