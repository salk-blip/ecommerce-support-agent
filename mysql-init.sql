CREATE DATABASE IF NOT EXISTS ecommerce_business CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;
CREATE DATABASE IF NOT EXISTS ecommerce_support_demo CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;
CREATE DATABASE IF NOT EXISTS ecommerce_business_demo CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;
GRANT ALL PRIVILEGES ON ecommerce_business.* TO 'ecommerce'@'%';
GRANT ALL PRIVILEGES ON ecommerce_support_demo.* TO 'ecommerce'@'%';
GRANT ALL PRIVILEGES ON ecommerce_business_demo.* TO 'ecommerce'@'%';
